"""Route-level coverage for the Copilot device-onboarding dashboard surface.

Every test drives the real FastAPI routes over the shared test application:
start, poll and status go through HTTP, store assertions read the real
database, and the GitHub/Copilot OAuth clients are replaced by fakes at the
service seam so no network is involved. The leakage assertions cover response
bodies, captured application logs, stored ciphertext columns, and audit rows.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

import app.modules.account_providers.copilot_auth as copilot_auth
from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_write_access,
)
from app.core.clients.copilot_oauth import (
    COPILOT_OAUTH_ERROR_MESSAGES,
    COPILOT_TRANSPORT_ERROR_MESSAGE,
    CopilotDeviceCode,
    CopilotDevicePending,
    CopilotOAuthError,
    CopilotSessionToken,
    GitHubTokens,
)
from app.core.crypto import TokenEncryptor
from app.core.exceptions import DashboardPermissionError
from app.db.models import AuditLog, ProviderAccount
from app.db.session import SessionLocal
from tests.integration.route_inventory import iter_api_routes, route_path

pytestmark = pytest.mark.integration

START_URL = "/api/provider-accounts/copilot/auth/start"
POLL_URL = "/api/provider-accounts/copilot/auth/poll"
STATUS_URL = "/api/provider-accounts/copilot/auth/status"

DEVICE_CODE = "copilot-device-code-secret"
USER_CODE = "ABCD-EFGH"
VERIFICATION_URL = "https://github.com/login/device"
ACCOUNT_KEY = "operator-copilot-key"
GITHUB_TOKEN = "ghu_durable-token-secret"
SESSION_TOKEN = "copilot-session-token-secret"
SESSION_API_ENDPOINT = "https://api.github.com"
SESSION_EXPIRES_AT = datetime(2026, 1, 1, 12, 0, 0)
SESSION_REFRESH_SECONDS = 1500
AUDIT_ACTION = "copilot_provider_account_onboarded"
EXPIRED_MESSAGE = COPILOT_OAUTH_ERROR_MESSAGES["expired_token"]
DENIED_MESSAGE = COPILOT_OAUTH_ERROR_MESSAGES["access_denied"]
PLAINTEXT_SECRETS = (DEVICE_CODE, GITHUB_TOKEN, SESSION_TOKEN)


class _FakeCopilotClient:
    """Deterministic stand-in for the three Copilot OAuth client entry points."""

    def __init__(self) -> None:
        self.device_offer = CopilotDeviceCode(
            device_code=DEVICE_CODE,
            user_code=USER_CODE,
            verification_url=VERIFICATION_URL,
            verification_url_complete=None,
            interval_seconds=5,
            expires_in_seconds=600,
        )
        self.poll_results: list[Any] = []
        self.exchange_results: list[Any] = []
        self.start_kwargs: list[dict[str, Any]] = []
        self.poll_kwargs: list[dict[str, Any]] = []
        self.exchange_kwargs: list[dict[str, Any]] = []

    async def request_github_device_code(self, **kwargs: Any) -> CopilotDeviceCode:
        self.start_kwargs.append(kwargs)
        return self.device_offer

    async def poll_github_device_token(self, **kwargs: Any) -> GitHubTokens | CopilotDevicePending:
        self.poll_kwargs.append(kwargs)
        assert isinstance(kwargs.get("device_code"), str)
        if self.poll_results:
            item = self.poll_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return CopilotDevicePending(slow_down=False)

    async def exchange_copilot_session_token(self, **kwargs: Any) -> CopilotSessionToken:
        self.exchange_kwargs.append(kwargs)
        assert isinstance(kwargs.get("github_token"), str)
        if self.exchange_results:
            item = self.exchange_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return _session_token()


def _session_token() -> CopilotSessionToken:
    return CopilotSessionToken(
        token=SESSION_TOKEN,
        expires_at=SESSION_EXPIRES_AT,
        refresh_in_seconds=SESSION_REFRESH_SECONDS,
        api_endpoint=SESSION_API_ENDPOINT,
    )


def _success_tokens() -> GitHubTokens:
    return GitHubTokens(
        github_token=GITHUB_TOKEN,
        token_type="bearer",
        scope="read:user",
        refresh_token=None,
        expires_at=None,
    )


@pytest_asyncio.fixture(autouse=True)
async def _reset_copilot_flow_store():
    await copilot_auth._COPILOT_DEVICE_FLOW_STORE.reset()
    yield
    await copilot_auth._COPILOT_DEVICE_FLOW_STORE.reset()


@pytest.fixture
def fake_copilot(monkeypatch: pytest.MonkeyPatch) -> _FakeCopilotClient:
    fake = _FakeCopilotClient()
    monkeypatch.setattr(copilot_auth, "request_github_device_code", fake.request_github_device_code)
    monkeypatch.setattr(copilot_auth, "poll_github_device_token", fake.poll_github_device_token)
    monkeypatch.setattr(copilot_auth, "exchange_copilot_session_token", fake.exchange_copilot_session_token)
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


async def _stored_copilot_rows() -> list[ProviderAccount]:
    async with SessionLocal() as session:
        result = await session.execute(select(ProviderAccount).where(ProviderAccount.provider_key == "github_copilot"))
        return list(result.scalars().all())


def _details(row: AuditLog) -> dict[str, object]:
    assert row.details is not None
    return json.loads(row.details)


async def _audit_rows(action: str = AUDIT_ACTION) -> list[AuditLog]:
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as session:
        result = await session.execute(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id))
        return list(result.scalars().all())


async def _start(client: AsyncClient, account_key: str = ACCOUNT_KEY) -> dict[str, Any]:
    response = await client.post(START_URL, json={"accountKey": account_key})
    assert response.status_code == 200, response.text
    return response.json()


async def _poll(client: AsyncClient, flow_id: str) -> dict[str, Any]:
    response = await client.post(POLL_URL, json={"flowId": flow_id})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_start_returns_operator_offer_without_the_device_code(
    async_client: AsyncClient, fake_copilot: _FakeCopilotClient
):
    body = await _start(async_client)
    assert body["flowId"] and body["flowId"] != DEVICE_CODE
    assert body["verificationUrl"] == VERIFICATION_URL
    assert body["userCode"] == USER_CODE
    assert body["intervalSeconds"] == 5
    assert body["expiresInSeconds"] == 600
    assert DEVICE_CODE not in str(body)
    # The shared pooled session is the opted-in egress path; no route exists.
    assert fake_copilot.start_kwargs[0]["allow_direct_egress"] is True
    assert "route" not in fake_copilot.start_kwargs[0]
    assert await _audit_rows() == []


@pytest.mark.asyncio
async def test_poll_pending_and_slow_down_widen_interval(async_client: AsyncClient, fake_copilot: _FakeCopilotClient):
    started = await _start(async_client)
    flow_id = str(started["flowId"])

    pending = await _poll(async_client, flow_id)
    assert pending["status"] == "pending"
    assert pending["intervalSeconds"] == 5
    assert pending["expiresInSeconds"] > 0
    assert pending["account"] is None
    assert fake_copilot.exchange_kwargs == []

    fake_copilot.poll_results.append(CopilotDevicePending(slow_down=True))
    slowed = await _poll(async_client, flow_id)
    assert slowed["status"] == "pending"
    assert slowed["intervalSeconds"] == 10
    assert fake_copilot.poll_kwargs[0]["allow_direct_egress"] is True
    assert fake_copilot.poll_kwargs[0]["device_code"] == DEVICE_CODE
    assert fake_copilot.exchange_kwargs == []


@pytest.mark.asyncio
async def test_poll_success_proves_onboards_and_answers_metadata_only(
    async_client: AsyncClient, fake_copilot: _FakeCopilotClient, caplog
):
    caplog.set_level(logging.DEBUG)
    started = await _start(async_client)
    flow_id = str(started["flowId"])

    fake_copilot.poll_results.append(_success_tokens())
    success = await _poll(async_client, flow_id)
    assert success["status"] == "success"
    # The proof exchange ran once, after the token poll, over the durable token.
    assert len(fake_copilot.exchange_kwargs) == 1
    assert fake_copilot.exchange_kwargs[0]["github_token"] == GITHUB_TOKEN
    assert fake_copilot.exchange_kwargs[0]["allow_direct_egress"] is True

    account = success["account"]
    assert account["provider"] == "github_copilot"
    assert account["accountKey"] == ACCOUNT_KEY
    assert account["state"] == "active"
    assert account["identitySubject"] is None
    assert account["email"] is None
    assert account["displayName"] is None
    assert success["created"] is True
    assert success["previousState"] is None
    # Safe session metadata only: never the token, never the API endpoint.
    assert success["sessionExpiresAt"] == SESSION_EXPIRES_AT.isoformat() + "Z"
    assert success["sessionRefreshInSeconds"] == SESSION_REFRESH_SECONDS
    assert SESSION_TOKEN not in str(success)
    assert SESSION_API_ENDPOINT not in str(success)

    rows = await _stored_copilot_rows()
    assert len(rows) == 1
    assert rows[0].account_key == ACCOUNT_KEY
    assert rows[0].identity_subject is None
    assert rows[0].email is None
    assert rows[0].display_name is None

    audit_rows = await _audit_rows()
    assert len(audit_rows) == 1
    assert audit_rows[0].target_type == "provider_account"
    assert audit_rows[0].target_id == f"github_copilot:{ACCOUNT_KEY}"
    assert _details(audit_rows[0]) == {
        "provider": "github_copilot",
        "account_key": ACCOUNT_KEY,
        "created": True,
        "previous_state": None,
    }

    repeat = await _poll(async_client, flow_id)
    assert repeat["status"] == "success"
    assert repeat["created"] is True
    assert repeat["sessionExpiresAt"] == SESSION_EXPIRES_AT.isoformat() + "Z"
    assert len(fake_copilot.poll_kwargs) == 1
    assert len(fake_copilot.exchange_kwargs) == 1
    assert len(await _audit_rows()) == 1
    assert len(await _stored_copilot_rows()) == 1

    for secret in PLAINTEXT_SECRETS:
        assert secret not in caplog.text


@pytest.mark.asyncio
async def test_success_stores_only_the_durable_token_encrypted(
    async_client: AsyncClient, fake_copilot: _FakeCopilotClient
):
    started = await _start(async_client)
    fake_copilot.poll_results.append(_success_tokens())
    response = await async_client.post(POLL_URL, json={"flowId": started["flowId"]})
    assert response.status_code == 200, response.text

    rows = await _stored_copilot_rows()
    assert len(rows) == 1
    encryptor = TokenEncryptor()
    assert encryptor.decrypt(rows[0].access_token_encrypted) == GITHUB_TOKEN
    assert rows[0].refresh_token_encrypted is None
    assert rows[0].id_token_encrypted is None
    assert rows[0].access_expires_at is None
    for secret in PLAINTEXT_SECRETS:
        assert secret.encode() not in rows[0].access_token_encrypted


@pytest.mark.asyncio
async def test_concurrent_polls_share_one_provider_exchange(
    async_client: AsyncClient,
    fake_copilot: _FakeCopilotClient,
    monkeypatch: pytest.MonkeyPatch,
):
    started = await _start(async_client)
    poll_calls = 0
    exchange_calls = 0

    async def delayed_poll(**kwargs: Any) -> GitHubTokens:
        nonlocal poll_calls
        poll_calls += 1
        await asyncio.sleep(0.05)
        return _success_tokens()

    async def delayed_exchange(**kwargs: Any) -> CopilotSessionToken:
        nonlocal exchange_calls
        exchange_calls += 1
        await asyncio.sleep(0.05)
        return _session_token()

    monkeypatch.setattr(copilot_auth, "poll_github_device_token", delayed_poll)
    monkeypatch.setattr(copilot_auth, "exchange_copilot_session_token", delayed_exchange)
    responses = await asyncio.gather(
        *[
            async_client.post(POLL_URL, json={"flowId": started["flowId"]}),
            async_client.post(POLL_URL, json={"flowId": started["flowId"]}),
        ]
    )

    assert [response.status_code for response in responses] == [200, 200]
    assert [response.json()["status"] for response in responses] == ["success", "success"]
    assert poll_calls == 1
    assert exchange_calls == 1
    assert len(await _stored_copilot_rows()) == 1
    assert len(await _audit_rows()) == 1


@pytest.mark.asyncio
async def test_unrelated_flow_polls_while_another_session_proof_is_pending(
    async_client: AsyncClient,
    fake_copilot: _FakeCopilotClient,
    monkeypatch: pytest.MonkeyPatch,
):
    first = await _start(async_client, "copilot-first")
    second = await _start(async_client, "copilot-second")
    proof_started = asyncio.Event()
    second_polled = asyncio.Event()
    release_proof = asyncio.Event()
    poll_calls = 0

    async def controlled_poll(**kwargs: Any) -> GitHubTokens:
        nonlocal poll_calls
        poll_calls += 1
        if poll_calls == 2:
            second_polled.set()
        return _success_tokens()

    async def controlled_exchange(**kwargs: Any) -> CopilotSessionToken:
        proof_started.set()
        await release_proof.wait()
        return _session_token()

    monkeypatch.setattr(copilot_auth, "poll_github_device_token", controlled_poll)
    monkeypatch.setattr(copilot_auth, "exchange_copilot_session_token", controlled_exchange)
    first_task = asyncio.create_task(async_client.post(POLL_URL, json={"flowId": first["flowId"]}))
    await asyncio.wait_for(proof_started.wait(), timeout=1)
    second_task = asyncio.create_task(async_client.post(POLL_URL, json={"flowId": second["flowId"]}))
    try:
        await asyncio.wait_for(second_polled.wait(), timeout=0.5)
    finally:
        release_proof.set()
        responses = await asyncio.gather(first_task, second_task)

    assert [response.status_code for response in responses] == [200, 200]
    assert [response.json()["status"] for response in responses] == ["success", "success"]
    assert poll_calls == 2
    assert len(await _stored_copilot_rows()) == 2
    assert len(await _audit_rows()) == 2


@pytest.mark.asyncio
async def test_transport_failure_keeps_flow_pending_then_recovers(
    async_client: AsyncClient, fake_copilot: _FakeCopilotClient
):
    started = await _start(async_client)
    flow_id = str(started["flowId"])

    fake_copilot.poll_results.append(CopilotOAuthError("transport_error", COPILOT_TRANSPORT_ERROR_MESSAGE))
    retryable = await _poll(async_client, flow_id)
    assert retryable["status"] == "pending"
    assert retryable["errorMessage"] == COPILOT_TRANSPORT_ERROR_MESSAGE
    assert fake_copilot.exchange_kwargs == []

    fake_copilot.poll_results.append(_success_tokens())
    success = await _poll(async_client, flow_id)
    assert success["status"] == "success"
    assert success["account"]["accountKey"] == ACCOUNT_KEY


@pytest.mark.asyncio
async def test_expired_and_denied_terminals_are_safe_and_idempotent(
    async_client: AsyncClient, fake_copilot: _FakeCopilotClient
):
    expired_flow = str((await _start(async_client))["flowId"])
    fake_copilot.poll_results.append(CopilotOAuthError("expired_token", EXPIRED_MESSAGE))
    expired = await _poll(async_client, expired_flow)
    assert expired["status"] == "expired"
    assert expired["account"] is None

    denied_flow = str((await _start(async_client))["flowId"])
    fake_copilot.poll_results.append(CopilotOAuthError("access_denied", DENIED_MESSAGE))
    denied = await _poll(async_client, denied_flow)
    assert denied["status"] == "denied"

    provider_polls = len(fake_copilot.poll_kwargs)
    for flow_id, status in ((expired_flow, "expired"), (denied_flow, "denied")):
        again = await _poll(async_client, flow_id)
        assert again["status"] == status
        assert fake_copilot.poll_results == []
    # Terminal re-polls never reach the provider again.
    assert len(fake_copilot.poll_kwargs) == provider_polls
    assert fake_copilot.exchange_kwargs == []

    assert await _stored_copilot_rows() == []
    assert await _audit_rows() == []


@pytest.mark.asyncio
async def test_proof_failure_is_terminal_and_writes_nothing(
    async_client: AsyncClient, fake_copilot: _FakeCopilotClient, caplog
):
    caplog.set_level(logging.DEBUG)
    started = await _start(async_client)
    flow_id = str(started["flowId"])
    internal_text = "session endpoint exploded with ghu=xyz"

    fake_copilot.poll_results.append(_success_tokens())
    fake_copilot.exchange_results.append(CopilotOAuthError("http_401", COPILOT_OAUTH_ERROR_MESSAGES["bad_credentials"]))
    outcome = await _poll(async_client, flow_id)
    assert outcome["status"] == "error"
    assert outcome["errorMessage"] == COPILOT_OAUTH_ERROR_MESSAGES["bad_credentials"]
    assert outcome["account"] is None

    repeat = await _poll(async_client, flow_id)
    assert repeat["status"] == "error"
    assert len(fake_copilot.poll_kwargs) == 1
    assert len(fake_copilot.exchange_kwargs) == 1

    assert await _stored_copilot_rows() == []
    assert await _audit_rows() == []
    for secret in PLAINTEXT_SECRETS:
        assert secret not in caplog.text
        assert secret not in str(outcome)
    assert internal_text not in str(outcome)


@pytest.mark.asyncio
async def test_unknown_flow_id_and_restart_loss_answer_not_found(
    async_client: AsyncClient, fake_copilot: _FakeCopilotClient
):
    missing = await async_client.post(POLL_URL, json={"flowId": "does-not-exist"})
    assert missing.status_code == 404, missing.text
    assert missing.json()["error"]["code"] == "copilot_flow_not_found"

    started = await _start(async_client)
    await copilot_auth._COPILOT_DEVICE_FLOW_STORE.reset()
    lost = await async_client.get(STATUS_URL, params={"flowId": started["flowId"]})
    assert lost.status_code == 404, lost.text
    assert lost.json()["error"]["code"] == "copilot_flow_not_found"


@pytest.mark.asyncio
async def test_blank_ids_answer_the_generic_validation_envelope(
    async_client: AsyncClient, fake_copilot: _FakeCopilotClient
):
    blank_key = await async_client.post(START_URL, json={"accountKey": "   "})
    assert blank_key.status_code == 422, blank_key.text
    assert blank_key.json()["error"]["code"] == "validation_error"
    assert fake_copilot.start_kwargs == []

    blank_flow = await async_client.post(POLL_URL, json={"flowId": "   "})
    assert blank_flow.status_code == 422, blank_flow.text
    assert blank_flow.json()["error"]["code"] == "validation_error"
    missing = await async_client.get(STATUS_URL)
    assert missing.status_code == 422, missing.text


@pytest.mark.asyncio
async def test_reimport_updates_one_record_and_audits_the_outcome(
    async_client: AsyncClient, fake_copilot: _FakeCopilotClient
):
    first = str((await _start(async_client))["flowId"])
    fake_copilot.poll_results.append(_success_tokens())
    first_outcome = await _poll(async_client, first)
    assert first_outcome["status"] == "success"
    assert first_outcome["created"] is True

    second = str((await _start(async_client))["flowId"])
    fake_copilot.poll_results.append(_success_tokens())
    second_outcome = await _poll(async_client, second)
    assert second_outcome["status"] == "success"
    assert second_outcome["created"] is False
    assert second_outcome["previousState"] == "active"
    assert second_outcome["account"]["accountKey"] == ACCOUNT_KEY

    assert len(await _stored_copilot_rows()) == 1
    audit_rows = await _audit_rows()
    assert len(audit_rows) == 2
    assert _details(audit_rows[1]) == {
        "provider": "github_copilot",
        "account_key": ACCOUNT_KEY,
        "created": False,
        "previous_state": "active",
    }


@pytest.mark.asyncio
async def test_pending_flow_cap_bounds_the_store(
    async_client: AsyncClient, fake_copilot: _FakeCopilotClient, monkeypatch
):
    monkeypatch.setattr(copilot_auth, "_MAX_PENDING_FLOWS", 2)
    first = await _start(async_client)
    second = await _start(async_client)
    assert first["flowId"] != second["flowId"]
    refused = await async_client.post(START_URL, json={"accountKey": ACCOUNT_KEY})
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "copilot_flow_limit_reached"


@pytest.mark.asyncio
async def test_expired_pending_flow_turns_terminal_and_frees_capacity(
    async_client: AsyncClient, fake_copilot: _FakeCopilotClient
):
    started = await _start(async_client)
    flow_id = str(started["flowId"])
    for flow in copilot_auth._COPILOT_DEVICE_FLOW_STORE._flows.values():
        flow.expires_at = time.time() - 1
    outcome = await _poll(async_client, flow_id)
    assert outcome["status"] == "expired"
    assert outcome["errorMessage"] == copilot_auth._EXPIRED_MESSAGE
    assert fake_copilot.poll_kwargs == []
    again = await _poll(async_client, flow_id)
    assert again["status"] == "expired"


@pytest.mark.asyncio
async def test_terminal_flows_are_pruned_oldest_first(
    async_client: AsyncClient, fake_copilot: _FakeCopilotClient, monkeypatch
):
    monkeypatch.setattr(copilot_auth, "_MAX_RETAINED_TERMINAL_FLOWS", 1)
    first = str((await _start(async_client))["flowId"])
    fake_copilot.poll_results.append(CopilotOAuthError("expired_token", EXPIRED_MESSAGE))
    assert (await _poll(async_client, first))["status"] == "expired"

    second = str((await _start(async_client))["flowId"])
    fake_copilot.poll_results.append(CopilotOAuthError("access_denied", DENIED_MESSAGE))
    assert (await _poll(async_client, second))["status"] == "denied"

    pruned = await async_client.post(POLL_URL, json={"flowId": first})
    assert pruned.status_code == 404, pruned.text
    kept = await _poll(async_client, second)
    assert kept["status"] == "denied"


@pytest.mark.asyncio
async def test_routes_require_admin_access(
    async_client: AsyncClient, app_instance: FastAPI, fake_copilot: _FakeCopilotClient
):
    app_instance.dependency_overrides[require_dashboard_admin_access] = _deny_admin()
    try:
        started = await async_client.post(START_URL, json={"accountKey": ACCOUNT_KEY})
        polled = await async_client.post(POLL_URL, json={"flowId": "unused"})
        status = await async_client.get(STATUS_URL, params={"flowId": "unused"})
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_admin_access, None)
    assert started.status_code == 403, started.text
    assert started.json()["error"]["code"] == "permission_denied"
    assert polled.status_code == 403, polled.text
    assert status.status_code == 403, status.text
    assert fake_copilot.start_kwargs == []
    assert await _audit_rows() == []


@pytest.mark.asyncio
async def test_routes_require_write_access(
    async_client: AsyncClient, app_instance: FastAPI, fake_copilot: _FakeCopilotClient
):
    app_instance.dependency_overrides[require_dashboard_write_access] = _deny_write()
    try:
        started = await async_client.post(START_URL, json={"accountKey": ACCOUNT_KEY})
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
async def test_no_route_on_the_surface_serves_a_model_request(app_instance: FastAPI):
    surface: dict[str, set[str]] = {}
    for context in iter_api_routes(app_instance):
        path = route_path(context)
        if not path.startswith("/api/provider-accounts/copilot/auth"):
            continue
        surface.setdefault(path, set()).update(context.methods or set())
    assert set(surface) == {START_URL, POLL_URL, STATUS_URL}
    for methods in surface.values():
        assert methods <= {"POST", "GET"}


@pytest.mark.asyncio
async def test_session_metadata_is_the_only_session_trace(async_client: AsyncClient, fake_copilot: _FakeCopilotClient):
    started = await _start(async_client)
    fake_copilot.poll_results.append(_success_tokens())
    success = await _poll(async_client, flow_id=str(started["flowId"]))
    assert success["sessionExpiresAt"] == SESSION_EXPIRES_AT.isoformat() + "Z"
    assert success["sessionRefreshInSeconds"] == SESSION_REFRESH_SECONDS

    status = await async_client.get(STATUS_URL, params={"flowId": started["flowId"]})
    assert status.status_code == 200, status.text
    assert status.json()["sessionExpiresAt"] == SESSION_EXPIRES_AT.isoformat() + "Z"

    rows = await _stored_copilot_rows()
    assert rows[0].access_token_encrypted is not None
    assert SESSION_TOKEN.encode() not in rows[0].access_token_encrypted
    audit_rows = await _audit_rows()
    assert len(audit_rows) == 1
    assert SESSION_TOKEN not in str(_details(audit_rows[0]))
