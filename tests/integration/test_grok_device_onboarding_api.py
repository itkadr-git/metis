"""Route-level coverage for the Grok device-onboarding dashboard surface.

Every test drives the real FastAPI routes over the shared test application:
start, poll and status go through HTTP, store assertions read the real
database, and the xAI OAuth client is replaced by fakes at the service seam so
no network is involved. The leakage assertions cover response bodies, captured
application logs, stored ciphertext columns, and audit rows.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

import app.modules.account_providers.grok_auth as grok_auth
from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_write_access,
)
from app.core.clients.xai_oauth import (
    XAI_OAUTH_ERROR_MESSAGES,
    XAI_TRANSPORT_ERROR_MESSAGE,
    XAI_UNKNOWN_ERROR_MESSAGE,
    XaiDeviceCode,
    XaiDevicePending,
    XaiOAuthError,
    XaiTokens,
)
from app.core.crypto import TokenEncryptor
from app.core.exceptions import DashboardPermissionError
from app.db.models import AuditLog, ProviderAccount
from app.db.session import SessionLocal

pytestmark = pytest.mark.integration

START_URL = "/api/provider-accounts/grok/auth/start"
POLL_URL = "/api/provider-accounts/grok/auth/poll"
STATUS_URL = "/api/provider-accounts/grok/auth/status"

DEVICE_CODE = "grok-device-code-secret"
USER_CODE = "ABCD-EFGH"
VERIFICATION_URL = "https://auth.x.ai/device"
SUBJECT = "xai-subject-1"
SUBJECT_EMAIL = "operator@example.com"
SUBJECT_NAME = "Operator"
ACCESS_TOKEN = "grok-access-token-secret"
REFRESH_TOKEN = "grok-refresh-token-secret"
ID_TOKEN = "grok-id-token-secret"
AUDIT_ACTION = "grok_provider_account_onboarded"
EXPIRED_MESSAGE = XAI_OAUTH_ERROR_MESSAGES["expired_token"]
DENIED_MESSAGE = XAI_OAUTH_ERROR_MESSAGES["access_denied"]
ONBOARD_URL = "/api/provider-accounts/onboard"
PLAINTEXT_SECRETS = (DEVICE_CODE, ACCESS_TOKEN, REFRESH_TOKEN, ID_TOKEN)

MANUAL_ONBOARD_PAYLOAD = {
    "provider": "grok",
    "accountKey": "manual-key",
    "identitySubject": SUBJECT,
    "accessToken": "manual-access-secret",
    "refreshToken": "manual-refresh-secret",
}


def _jwt(payload: dict[str, Any]) -> str:
    body = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"header.{body}.signature"


def _success_tokens(
    *,
    subject: str | None = SUBJECT,
    refresh_token: str | None = REFRESH_TOKEN,
    id_token: str | None = ID_TOKEN,
) -> XaiTokens:
    claims: dict[str, Any] = {"email": SUBJECT_EMAIL, "name": SUBJECT_NAME}
    if subject is not None:
        claims["sub"] = subject
    return XaiTokens(
        access_token=_jwt(claims),
        refresh_token=refresh_token,
        expires_at=None,
        scope=None,
        id_token=id_token,
    )


class _FakeXaiClient:
    """Deterministic stand-in for the two xAI OAuth client entry points."""

    def __init__(self) -> None:
        self.device_offer = XaiDeviceCode(
            device_code=DEVICE_CODE,
            user_code=USER_CODE,
            verification_url=VERIFICATION_URL,
            verification_url_complete=None,
            interval_seconds=5,
            expires_in_seconds=600,
        )
        self.poll_results: list[Any] = []
        self.start_kwargs: list[dict[str, Any]] = []
        self.poll_kwargs: list[dict[str, Any]] = []

    async def request_xai_device_code(self, **kwargs: Any) -> XaiDeviceCode:
        self.start_kwargs.append(kwargs)
        return self.device_offer

    async def poll_xai_device_token(self, **kwargs: Any) -> XaiTokens | XaiDevicePending:
        self.poll_kwargs.append(kwargs)
        assert isinstance(kwargs.get("device_code"), str)
        if self.poll_results:
            item = self.poll_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return XaiDevicePending(slow_down=False)


@pytest_asyncio.fixture(autouse=True)
async def _reset_grok_flow_store():
    await grok_auth._GROK_DEVICE_FLOW_STORE.reset()
    yield
    await grok_auth._GROK_DEVICE_FLOW_STORE.reset()


@pytest.fixture
def fake_xai(monkeypatch: pytest.MonkeyPatch) -> _FakeXaiClient:
    fake = _FakeXaiClient()
    monkeypatch.setattr(grok_auth, "request_xai_device_code", fake.request_xai_device_code)
    monkeypatch.setattr(grok_auth, "poll_xai_device_token", fake.poll_xai_device_token)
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


async def _stored_grok_rows() -> list[ProviderAccount]:
    async with SessionLocal() as session:
        result = await session.execute(select(ProviderAccount).where(ProviderAccount.provider_key == "grok"))
        return list(result.scalars().all())


def _details(row: AuditLog) -> dict[str, object]:
    assert row.details is not None
    return json.loads(row.details)


async def _audit_rows(action: str = AUDIT_ACTION) -> list[AuditLog]:
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as session:
        result = await session.execute(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id))
        return list(result.scalars().all())


async def _start(client: AsyncClient) -> dict[str, Any]:
    response = await client.post(START_URL)
    assert response.status_code == 200, response.text
    return response.json()


async def _poll(client: AsyncClient, flow_id: str) -> dict[str, Any]:
    response = await client.post(POLL_URL, json={"flowId": flow_id})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_start_returns_operator_offer_without_the_device_code(
    async_client: AsyncClient, fake_xai: _FakeXaiClient
):
    body = await _start(async_client)
    assert body["flowId"] and body["flowId"] != DEVICE_CODE
    assert body["verificationUrl"] == VERIFICATION_URL
    assert body["userCode"] == USER_CODE
    assert body["intervalSeconds"] == 5
    assert body["expiresInSeconds"] == 600
    assert DEVICE_CODE not in str(body)
    # The shared pooled session is the opted-in egress path; no route exists.
    assert fake_xai.start_kwargs[0]["allow_direct_egress"] is True
    assert "route" not in fake_xai.start_kwargs[0]
    assert await _audit_rows() == []


@pytest.mark.asyncio
async def test_poll_pending_and_slow_down_widen_interval(async_client: AsyncClient, fake_xai: _FakeXaiClient):
    started = await _start(async_client)
    flow_id = str(started["flowId"])

    pending = await _poll(async_client, flow_id)
    assert pending["status"] == "pending"
    assert pending["intervalSeconds"] == 5
    assert pending["expiresInSeconds"] > 0
    assert pending["account"] is None

    fake_xai.poll_results.append(XaiDevicePending(slow_down=True))
    slowed = await _poll(async_client, flow_id)
    assert slowed["status"] == "pending"
    assert slowed["intervalSeconds"] == 10
    assert fake_xai.poll_kwargs[0]["allow_direct_egress"] is True
    assert fake_xai.poll_kwargs[0]["device_code"] == DEVICE_CODE


@pytest.mark.asyncio
async def test_poll_success_onboards_once_audits_once_and_stays_idempotent(
    async_client: AsyncClient, fake_xai: _FakeXaiClient, caplog
):
    caplog.set_level(logging.DEBUG)
    started = await _start(async_client)
    flow_id = str(started["flowId"])

    fake_xai.poll_results.append(_success_tokens())
    success = await _poll(async_client, flow_id)
    assert success["status"] == "success"
    account = success["account"]
    assert account["provider"] == "grok"
    assert account["accountKey"] == SUBJECT
    assert account["state"] == "active"
    assert account["email"] == SUBJECT_EMAIL
    assert account["displayName"] == SUBJECT_NAME
    assert account["identitySubject"] == SUBJECT
    assert success["created"] is True
    assert success["previousState"] is None

    rows = await _stored_grok_rows()
    assert len(rows) == 1
    assert rows[0].identity_subject == SUBJECT
    assert ACCESS_TOKEN.encode() not in rows[0].access_token_encrypted

    audit_rows = await _audit_rows()
    assert len(audit_rows) == 1
    assert audit_rows[0].target_type == "provider_account"
    assert audit_rows[0].target_id == f"grok:{SUBJECT}"
    assert _details(audit_rows[0]) == {
        "provider": "grok",
        "account_key": SUBJECT,
        "created": True,
        "previous_state": None,
    }

    repeat = await _poll(async_client, flow_id)
    assert repeat["status"] == "success"
    assert repeat["created"] is True
    assert repeat["account"]["accountKey"] == SUBJECT
    assert len(await _audit_rows()) == 1
    assert len(await _stored_grok_rows()) == 1

    for secret in PLAINTEXT_SECRETS:
        assert secret not in caplog.text


@pytest.mark.asyncio
async def test_concurrent_polls_share_one_provider_exchange(
    async_client: AsyncClient,
    fake_xai: _FakeXaiClient,
    monkeypatch: pytest.MonkeyPatch,
):
    started = await _start(async_client)
    calls = 0

    async def delayed_poll(**kwargs: Any) -> XaiTokens:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return _success_tokens()

    monkeypatch.setattr(grok_auth, "poll_xai_device_token", delayed_poll)
    responses = await asyncio.gather(
        *[
            async_client.post(POLL_URL, json={"flowId": started["flowId"]}),
            async_client.post(POLL_URL, json={"flowId": started["flowId"]}),
        ]
    )

    assert [response.status_code for response in responses] == [200, 200]
    assert [response.json()["status"] for response in responses] == ["success", "success"]
    assert calls == 1
    assert len(await _stored_grok_rows()) == 1
    assert len(await _audit_rows()) == 1


@pytest.mark.asyncio
async def test_poll_success_stores_all_three_tokens_encrypted(async_client: AsyncClient, fake_xai: _FakeXaiClient):
    started = await _start(async_client)
    fake_xai.poll_results.append(_success_tokens())
    response = await async_client.post(POLL_URL, json={"flowId": started["flowId"]})
    assert response.status_code == 200, response.text

    rows = await _stored_grok_rows()
    assert len(rows) == 1
    encryptor = TokenEncryptor()
    assert encryptor.decrypt(rows[0].access_token_encrypted) == _success_tokens().access_token
    assert rows[0].refresh_token_encrypted is not None
    assert encryptor.decrypt(rows[0].refresh_token_encrypted) == REFRESH_TOKEN
    assert rows[0].id_token_encrypted is not None
    assert encryptor.decrypt(rows[0].id_token_encrypted) == ID_TOKEN
    assert ACCESS_TOKEN.encode() not in rows[0].access_token_encrypted
    assert REFRESH_TOKEN.encode() not in rows[0].refresh_token_encrypted


@pytest.mark.asyncio
async def test_transport_failure_keeps_flow_pending_then_recovers(async_client: AsyncClient, fake_xai: _FakeXaiClient):
    started = await _start(async_client)
    flow_id = str(started["flowId"])

    fake_xai.poll_results.append(XaiOAuthError("transport_error", XAI_TRANSPORT_ERROR_MESSAGE))
    retryable = await _poll(async_client, flow_id)
    assert retryable["status"] == "pending"
    assert retryable["errorMessage"] == XAI_TRANSPORT_ERROR_MESSAGE

    fake_xai.poll_results.append(_success_tokens())
    success = await _poll(async_client, flow_id)
    assert success["status"] == "success"
    assert success["account"]["accountKey"] == SUBJECT


@pytest.mark.asyncio
async def test_expired_and_denied_terminals_are_safe_and_idempotent(
    async_client: AsyncClient, fake_xai: _FakeXaiClient
):
    expired_flow = str((await _start(async_client))["flowId"])
    fake_xai.poll_results.append(XaiOAuthError("expired_token", EXPIRED_MESSAGE))
    expired = await _poll(async_client, expired_flow)
    assert expired["status"] == "expired"
    assert expired["account"] is None

    denied_flow = str((await _start(async_client))["flowId"])
    fake_xai.poll_results.append(XaiOAuthError("access_denied", DENIED_MESSAGE))
    denied = await _poll(async_client, denied_flow)
    assert denied["status"] == "denied"

    provider_polls = len(fake_xai.poll_kwargs)
    for flow_id, status in ((expired_flow, "expired"), (denied_flow, "denied")):
        again = await _poll(async_client, flow_id)
        assert again["status"] == status
        assert fake_xai.poll_results == []
    # Terminal re-polls never reach the provider again.
    assert len(fake_xai.poll_kwargs) == provider_polls

    assert await _stored_grok_rows() == []
    assert await _audit_rows() == []


@pytest.mark.asyncio
async def test_unknown_provider_failure_is_a_generic_safe_terminal(async_client: AsyncClient, fake_xai: _FakeXaiClient):
    started = await _start(async_client)
    internal_text = "upstream exploded with device=xyz"
    fake_xai.poll_results.append(XaiOAuthError("http_500", XAI_UNKNOWN_ERROR_MESSAGE))
    outcome = await _poll(async_client, str(started["flowId"]))
    assert outcome["status"] == "error"
    assert outcome["errorMessage"] == XAI_UNKNOWN_ERROR_MESSAGE
    assert internal_text not in str(outcome)
    assert await _stored_grok_rows() == []


@pytest.mark.asyncio
async def test_unknown_flow_id_and_restart_loss_answer_not_found(async_client: AsyncClient):
    missing = await async_client.post(POLL_URL, json={"flowId": "does-not-exist"})
    assert missing.status_code == 404, missing.text
    assert missing.json()["error"]["code"] == "grok_flow_not_found"

    started = await _start(async_client)
    await grok_auth._GROK_DEVICE_FLOW_STORE.reset()
    lost = await async_client.get(STATUS_URL, params={"flowId": started["flowId"]})
    assert lost.status_code == 404, lost.text
    assert lost.json()["error"]["code"] == "grok_flow_not_found"


@pytest.mark.asyncio
async def test_shape_failures_after_success_never_write(async_client: AsyncClient, fake_xai: _FakeXaiClient):
    started = await _start(async_client)
    fake_xai.poll_results.append(_success_tokens(subject=None))
    no_subject = await _poll(async_client, str(started["flowId"]))
    assert no_subject["status"] == "error"
    assert no_subject["errorMessage"] == grok_auth._MISSING_IDENTITY_MESSAGE
    assert await _stored_grok_rows() == []

    second = str((await _start(async_client))["flowId"])
    fake_xai.poll_results.append(_success_tokens(refresh_token=None))
    no_refresh = await _poll(async_client, second)
    assert no_refresh["status"] == "error"
    assert no_refresh["errorMessage"] == grok_auth._MISSING_REFRESH_MESSAGE
    assert await _stored_grok_rows() == []
    assert await _audit_rows() == []


@pytest.mark.asyncio
async def test_duplicate_subject_refused_through_existing_onboarding(
    async_client: AsyncClient, fake_xai: _FakeXaiClient, caplog
):
    caplog.set_level(logging.DEBUG)
    manual = await async_client.post(ONBOARD_URL, json=MANUAL_ONBOARD_PAYLOAD)
    assert manual.status_code == 200, manual.text

    started = await _start(async_client)
    fake_xai.poll_results.append(_success_tokens())
    outcome = await _poll(async_client, str(started["flowId"]))
    assert outcome["status"] == "error"
    assert "manual-key" in str(outcome["errorMessage"])
    assert SUBJECT in str(outcome["errorMessage"])

    rows = await _stored_grok_rows()
    assert len(rows) == 1
    assert rows[0].account_key == "manual-key"
    encryptor = TokenEncryptor()
    assert encryptor.decrypt(rows[0].access_token_encrypted) == "manual-access-secret"
    for secret in PLAINTEXT_SECRETS:
        assert secret not in str(outcome)
        assert secret not in caplog.text
    assert await _audit_rows() == []


@pytest.mark.asyncio
async def test_pending_flow_cap_bounds_the_store(async_client: AsyncClient, fake_xai: _FakeXaiClient, monkeypatch):
    monkeypatch.setattr(grok_auth, "_MAX_PENDING_FLOWS", 2)
    first = await _start(async_client)
    second = await _start(async_client)
    assert first["flowId"] != second["flowId"]
    refused = await async_client.post(START_URL)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "grok_flow_limit_reached"


@pytest.mark.asyncio
async def test_expired_pending_flow_turns_terminal_and_frees_capacity(
    async_client: AsyncClient, fake_xai: _FakeXaiClient
):
    started = await _start(async_client)
    flow_id = str(started["flowId"])
    for flow in grok_auth._GROK_DEVICE_FLOW_STORE._flows.values():
        flow.expires_at = time.time() - 1
    outcome = await _poll(async_client, flow_id)
    assert outcome["status"] == "expired"
    assert outcome["errorMessage"] == grok_auth._EXPIRED_MESSAGE
    assert fake_xai.poll_kwargs == []
    again = await _poll(async_client, flow_id)
    assert again["status"] == "expired"


@pytest.mark.asyncio
async def test_terminal_flows_are_pruned_oldest_first(async_client: AsyncClient, fake_xai: _FakeXaiClient, monkeypatch):
    monkeypatch.setattr(grok_auth, "_MAX_RETAINED_TERMINAL_FLOWS", 1)
    first = str((await _start(async_client))["flowId"])
    fake_xai.poll_results.append(XaiOAuthError("expired_token", EXPIRED_MESSAGE))
    assert (await _poll(async_client, first))["status"] == "expired"

    second = str((await _start(async_client))["flowId"])
    fake_xai.poll_results.append(XaiOAuthError("access_denied", DENIED_MESSAGE))
    assert (await _poll(async_client, second))["status"] == "denied"

    pruned = await async_client.post(POLL_URL, json={"flowId": first})
    assert pruned.status_code == 404, pruned.text
    kept = await _poll(async_client, second)
    assert kept["status"] == "denied"


@pytest.mark.asyncio
async def test_routes_require_admin_access(async_client: AsyncClient, app_instance: FastAPI):
    app_instance.dependency_overrides[require_dashboard_admin_access] = _deny_admin()
    try:
        started = await async_client.post(START_URL)
        polled = await async_client.post(POLL_URL, json={"flowId": "unused"})
        status = await async_client.get(STATUS_URL, params={"flowId": "unused"})
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_admin_access, None)
    assert started.status_code == 403, started.text
    assert started.json()["error"]["code"] == "permission_denied"
    assert polled.status_code == 403, polled.text
    assert status.status_code == 403, status.text
    assert await _audit_rows() == []


@pytest.mark.asyncio
async def test_routes_require_write_access(async_client: AsyncClient, app_instance: FastAPI):
    app_instance.dependency_overrides[require_dashboard_write_access] = _deny_write()
    try:
        started = await async_client.post(START_URL)
        polled = await async_client.post(POLL_URL, json={"flowId": "unused"})
        status = await async_client.get(STATUS_URL, params={"flowId": "unused"})
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_write_access, None)
    assert started.status_code == 403, started.text
    assert polled.status_code == 403, polled.text
    assert polled.json()["error"]["code"] == "read_only_access"
    assert status.status_code == 403, status.text
    assert await _audit_rows() == []


@pytest.mark.asyncio
async def test_blank_flow_id_answers_the_generic_validation_envelope(async_client: AsyncClient):
    blank = await async_client.post(POLL_URL, json={"flowId": "   "})
    assert blank.status_code == 422, blank.text
    assert blank.json()["error"]["code"] == "validation_error"
    missing = await async_client.get(STATUS_URL)
    assert missing.status_code == 422, missing.text
