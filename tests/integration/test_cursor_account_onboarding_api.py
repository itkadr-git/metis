"""Route-level coverage for the Cursor account-onboarding dashboard surface.

Every test drives the real FastAPI route over the shared test application:
`POST /api/provider-accounts/cursor/onboard` goes through HTTP, store and
audit assertions read the real database, and the Cursor auth/usage client is
replaced by a fake at the module seam so no network is involved. The leakage
assertions cover response bodies, captured application logs, stored
ciphertext columns, and audit rows.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

import app.modules.account_providers.cursor as cursor_onboarding
from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_write_access,
)
from app.core.clients.cursor import (
    CursorClientError,
    CursorExchangeResult,
    CursorPlanUsage,
    CursorSpendLimitUsage,
    CursorUsageSnapshot,
)
from app.core.crypto import TokenEncryptor
from app.core.exceptions import DashboardPermissionError
from app.db.models import AuditLog, ProviderAccount
from app.db.session import SessionLocal

pytestmark = pytest.mark.integration

ONBOARD_URL = "/api/provider-accounts/cursor/onboard"
STATE_URL = "/api/provider-accounts/cursor/{account_key}/state"
AUDIT_ACTION = "cursor_provider_account_onboarded"

SECRET_API_KEY = "crsr_integration_secret_key_value"
SECRET_ACCESS_TOKEN = "cursor-exchanged-access-token-secret"
ROTATED_ACCESS_TOKEN = "cursor-rotated-access-token-secret"
ACCOUNT_KEY = "operator-cursor-account-key"
UPSTREAM_DISPLAY_MESSAGE = "upstream says rotate your key now"
UPSTREAM_LIMIT_TYPE = "pooled_limit_block"
EXCHANGE_FAILED_MESSAGE = "Cursor API key exchange failed (401)"
USAGE_FAILED_MESSAGE = "Cursor usage fetch failed (500)"
PLAINTEXT_SECRETS = (SECRET_API_KEY, SECRET_ACCESS_TOKEN, ROTATED_ACCESS_TOKEN)

PAYLOAD = {"apiKey": SECRET_API_KEY, "accountKey": ACCOUNT_KEY}


def _usage_snapshot() -> CursorUsageSnapshot:
    return CursorUsageSnapshot(
        billing_cycle_start_ms=1_700_000_000_000,
        billing_cycle_end_ms=1_700_259_200_000,
        plan_usage=CursorPlanUsage(
            totalSpend=1500,
            includedSpend=2000,
            remaining=500,
            limit=2000,
            totalPercentUsed=75.0,
        ),
        spend_limit_usage=CursorSpendLimitUsage(
            totalSpend=1500,
            pooledLimit=5000,
            pooledUsed=1500,
            pooledRemaining=3500,
            limitType=UPSTREAM_LIMIT_TYPE,
        ),
        enabled=True,
        display_message=UPSTREAM_DISPLAY_MESSAGE,
    )


class _FakeCursorClient:
    """Deterministic stand-in for the two Cursor client entry points."""

    def __init__(self) -> None:
        self.exchange_kwargs: list[dict[str, Any]] = []
        self.usage_kwargs: list[dict[str, Any]] = []
        self.exchange_results: list[Any] = []
        self.usage_results: list[Any] = []

    async def exchange_user_api_key(self, api_key: str, **kwargs: Any) -> CursorExchangeResult:
        self.exchange_kwargs.append({"api_key": api_key, **kwargs})
        assert isinstance(kwargs.get("api_key", api_key), str)
        if self.exchange_results:
            item = self.exchange_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return CursorExchangeResult(access_token=SECRET_ACCESS_TOKEN)

    async def fetch_current_period_usage(self, access_token: str, **kwargs: Any) -> CursorUsageSnapshot:
        self.usage_kwargs.append({"access_token": access_token, **kwargs})
        if self.usage_results:
            item = self.usage_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return _usage_snapshot()


@pytest.fixture
def fake_cursor(monkeypatch: pytest.MonkeyPatch) -> _FakeCursorClient:
    fake = _FakeCursorClient()
    monkeypatch.setattr(cursor_onboarding, "exchange_user_api_key", fake.exchange_user_api_key)
    monkeypatch.setattr(cursor_onboarding, "fetch_current_period_usage", fake.fetch_current_period_usage)
    return fake


def _deny_admin():
    async def _raise() -> None:
        raise DashboardPermissionError("denied", code="permission_denied")

    return _raise


def _deny_write():
    async def _raise() -> None:
        raise DashboardPermissionError(
            "Read-only dashboard access cannot modify dashboard state",
            code="read_only_access",
        )

    return _raise


async def _stored_cursor_rows() -> list[ProviderAccount]:
    async with SessionLocal() as session:
        result = await session.execute(select(ProviderAccount).where(ProviderAccount.provider_key == "cursor"))
        return list(result.scalars().all())


async def _audit_rows(action: str = AUDIT_ACTION) -> list[AuditLog]:
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as session:
        result = await session.execute(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id))
        return list(result.scalars().all())


def _details(row: AuditLog) -> dict[str, object]:
    assert row.details is not None
    return json.loads(row.details)


async def _onboard(client: AsyncClient, payload: dict[str, Any] | None = None) -> Any:
    return await client.post(ONBOARD_URL, json=PAYLOAD if payload is None else payload)


@pytest.mark.asyncio
async def test_onboard_success_stores_account_and_reports_safe_usage(
    async_client: AsyncClient, fake_cursor: _FakeCursorClient, caplog
):
    caplog.set_level(logging.DEBUG)
    response = await _onboard(async_client)
    assert response.status_code == 200, response.text
    body = response.json()

    account = body["account"]
    assert account["provider"] == "cursor"
    assert account["accountKey"] == ACCOUNT_KEY
    assert account["state"] == "active"
    assert account["identitySubject"] is None
    assert body["created"] is True
    assert body["previousState"] is None

    usage = body["usage"]
    assert usage["billingCycleStartMs"] == 1_700_000_000_000
    assert usage["billingCycleEndMs"] == 1_700_259_200_000
    assert usage["enabled"] is True
    assert usage["planUsage"]["totalSpendCents"] == 1500
    assert usage["planUsage"]["remainingCents"] == 500
    assert usage["planUsage"]["totalPercentUsed"] == 75.0
    assert usage["spendLimitUsage"]["pooledLimitCents"] == 5000
    assert usage["spendLimitUsage"]["pooledRemainingCents"] == 3500
    # No credential field and no upstream text on the response.
    assert "apiKey" not in body
    assert UPSTREAM_DISPLAY_MESSAGE not in json.dumps(body)
    assert UPSTREAM_LIMIT_TYPE not in json.dumps(body)

    # One exchange and one usage proof, on the opted-in egress path.
    assert fake_cursor.exchange_kwargs == [{"api_key": SECRET_API_KEY, "allow_direct_egress": True}]
    assert fake_cursor.usage_kwargs == [{"access_token": SECRET_ACCESS_TOKEN, "allow_direct_egress": True}]

    rows = await _stored_cursor_rows()
    assert len(rows) == 1
    encryptor = TokenEncryptor()
    assert rows[0].identity_subject is None
    assert rows[0].refresh_token_encrypted is not None
    assert encryptor.decrypt(rows[0].access_token_encrypted) == SECRET_ACCESS_TOKEN
    assert encryptor.decrypt(rows[0].refresh_token_encrypted) == SECRET_API_KEY
    assert SECRET_ACCESS_TOKEN.encode() not in rows[0].access_token_encrypted

    audit_rows = await _audit_rows()
    assert len(audit_rows) == 1
    assert audit_rows[0].target_type == "provider_account"
    assert audit_rows[0].target_id == f"cursor:{ACCOUNT_KEY}"
    assert _details(audit_rows[0]) == {
        "provider": "cursor",
        "account_key": ACCOUNT_KEY,
        "created": True,
        "previous_state": None,
    }

    for secret in PLAINTEXT_SECRETS:
        assert secret not in caplog.text
    assert UPSTREAM_DISPLAY_MESSAGE not in caplog.text


@pytest.mark.asyncio
async def test_exchange_failure_answers_safe_upstream_envelope_and_writes_nothing(
    async_client: AsyncClient, fake_cursor: _FakeCursorClient
):
    fake_cursor.exchange_results.append(CursorClientError("http_401", EXCHANGE_FAILED_MESSAGE, 401))
    response = await _onboard(async_client)
    assert response.status_code == 502, response.text
    assert response.json()["error"]["code"] == "http_401"
    assert response.json()["error"]["message"] == EXCHANGE_FAILED_MESSAGE
    assert SECRET_API_KEY not in response.text

    assert len(fake_cursor.exchange_kwargs) == 1  # no retry
    assert fake_cursor.usage_kwargs == []
    assert await _stored_cursor_rows() == []
    assert await _audit_rows() == []


@pytest.mark.asyncio
async def test_usage_failure_answers_safe_upstream_envelope_and_writes_nothing(
    async_client: AsyncClient, fake_cursor: _FakeCursorClient
):
    fake_cursor.usage_results.append(CursorClientError("http_500", USAGE_FAILED_MESSAGE, 500))
    response = await _onboard(async_client)
    assert response.status_code == 502, response.text
    assert response.json()["error"]["code"] == "http_500"
    assert response.json()["error"]["message"] == USAGE_FAILED_MESSAGE
    assert SECRET_API_KEY not in response.text

    assert await _stored_cursor_rows() == []
    assert await _audit_rows() == []


@pytest.mark.asyncio
async def test_blank_fields_answer_the_generic_validation_envelope(
    async_client: AsyncClient, fake_cursor: _FakeCursorClient
):
    blank_key = await _onboard(async_client, {"apiKey": "   ", "accountKey": ACCOUNT_KEY})
    assert blank_key.status_code == 422, blank_key.text
    assert blank_key.json()["error"]["code"] == "validation_error"

    blank_account = await _onboard(async_client, {"apiKey": SECRET_API_KEY, "accountKey": ""})
    assert blank_account.status_code == 422, blank_account.text
    assert blank_account.json()["error"]["code"] == "validation_error"

    assert fake_cursor.exchange_kwargs == []
    assert await _stored_cursor_rows() == []
    assert await _audit_rows() == []


@pytest.mark.asyncio
async def test_reimport_updates_one_record_and_audits_both_outcomes(
    async_client: AsyncClient, fake_cursor: _FakeCursorClient
):
    first = await _onboard(async_client)
    assert first.status_code == 200, first.text
    assert first.json()["created"] is True

    fake_cursor.exchange_results.append(CursorExchangeResult(access_token=ROTATED_ACCESS_TOKEN))
    second = await _onboard(async_client)
    assert second.status_code == 200, second.text
    assert second.json()["created"] is False
    assert second.json()["previousState"] == "active"

    rows = await _stored_cursor_rows()
    assert len(rows) == 1
    encryptor = TokenEncryptor()
    assert encryptor.decrypt(rows[0].access_token_encrypted) == ROTATED_ACCESS_TOKEN
    assert rows[0].refresh_token_encrypted is not None
    assert encryptor.decrypt(rows[0].refresh_token_encrypted) == SECRET_API_KEY

    audit_rows = await _audit_rows()
    assert [details["created"] for details in map(_details, audit_rows)] == [True, False]
    assert _details(audit_rows[1])["previous_state"] == "active"


@pytest.mark.asyncio
async def test_banned_record_refuses_reimport_with_safe_conflict(
    async_client: AsyncClient, fake_cursor: _FakeCursorClient
):
    first = await _onboard(async_client)
    assert first.status_code == 200, first.text
    banned = await async_client.post(
        STATE_URL.format(account_key=ACCOUNT_KEY),
        json={"state": "banned"},
    )
    assert banned.status_code == 200, banned.text

    refused = await _onboard(async_client)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "provider_state_transition_invalid"
    assert SECRET_API_KEY not in refused.text

    rows = await _stored_cursor_rows()
    assert len(rows) == 1
    assert rows[0].state == "banned"
    assert TokenEncryptor().decrypt(rows[0].access_token_encrypted) == SECRET_ACCESS_TOKEN


@pytest.mark.asyncio
async def test_route_requires_admin_access(async_client: AsyncClient, app_instance: FastAPI):
    app_instance.dependency_overrides[require_dashboard_admin_access] = _deny_admin()
    try:
        response = await _onboard(async_client)
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_admin_access, None)
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "permission_denied"
    assert await _stored_cursor_rows() == []
    assert await _audit_rows() == []


@pytest.mark.asyncio
async def test_route_requires_write_access(async_client: AsyncClient, app_instance: FastAPI):
    app_instance.dependency_overrides[require_dashboard_write_access] = _deny_write()
    try:
        response = await _onboard(async_client)
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_write_access, None)
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "read_only_access"
    assert await _stored_cursor_rows() == []
    assert await _audit_rows() == []
