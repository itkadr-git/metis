from __future__ import annotations

import asyncio
from collections.abc import Callable
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dependencies import require_dashboard_admin_access, require_dashboard_write_access
from app.core.clients import cursor
from app.core.clients import cursor_browser as sdk
from app.core.crypto import TokenEncryptor
from app.core.exceptions import DashboardPermissionError
from app.db.models import AuditLog, ProviderAccount
from app.db.session import SessionLocal
from app.modules.account_providers.cursor_approval import CursorApprovals
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE

pytestmark = pytest.mark.integration
BASE = "/api/provider-accounts/cursor/auth"
URL = (
    "https://cursor.com/loginDeepControl?challenge="
    + "A" * 43
    + "&uuid=80000000-0000-4000-8000-000000000001&mode=login&redirectTarget=sdk"
)
KEY = "test-browser-personal-key"
TOKEN = "test-browser-exchanged-token"


class Approval:
    def __init__(self) -> None:
        self.approve = asyncio.Event()
        self.finished = asyncio.Event()
        self.started = 0
        self.exchange = AsyncMock(return_value=cursor.CursorExchangeResult(TOKEN))
        self.verify = AsyncMock(return_value=cursor.CursorUser(42, "owner@example.org"))
        self.catalog = AsyncMock(return_value=("browser-code",))
        self.proof = AsyncMock(
            return_value=cursor.CursorUsageSnapshot(plan_usage=cursor.CursorPlanUsage(remaining=400))
        )

    async def login(self, announce: Callable[[str], None]) -> sdk.PersonalGrant:
        self.started += 1
        try:
            announce(URL)
            await self.approve.wait()
            return sdk.PersonalGrant(KEY, 4_102_444_800_000)
        finally:
            self.finished.set()


@pytest.fixture(autouse=True)
def approval(monkeypatch: pytest.MonkeyPatch) -> Approval:
    attempt = Approval()
    monkeypatch.setattr(sdk, "login", attempt.login)
    monkeypatch.setattr(cursor, "fetch_user", attempt.verify)
    monkeypatch.setattr(cursor, "exchange_user_api_key", attempt.exchange)
    monkeypatch.setattr(cursor, "fetch_current_period_usage", attempt.proof)
    monkeypatch.setattr(cursor, "list_cursor_models", attempt.catalog)
    return attempt


async def _start(client: AsyncClient) -> dict[str, str]:
    response = await client.post(f"{BASE}/start", json={})
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    body = response.json()
    assert set(body) == {"flowId", "verificationUrl", "intervalSeconds", "expiresInSeconds"}
    assert body["verificationUrl"] == URL and body["intervalSeconds"] == 2
    assert 0 < body["expiresInSeconds"] <= 180
    assert KEY not in response.text and TOKEN not in response.text
    return {"flowId": body["flowId"]}


async def _no_writes() -> None:
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as session:
        assert not (await session.scalars(select(ProviderAccount))).all()
        assert not (await session.scalars(select(AuditLog).where(AuditLog.target_type == "provider_account"))).all()


async def test_browser_approval_operations_are_registered(async_client: AsyncClient) -> None:
    paths = (await async_client.get("/openapi.json")).json()["paths"]
    for action in ("start", "poll", "cancel"):
        assert set(paths.get(f"{BASE}/{action}", {})) == {"post"}


async def test_personal_approval_imports_once(
    async_client: AsyncClient, approval: Approval, caplog: pytest.LogCaptureFixture
) -> None:
    flow = await _start(async_client)
    waiting = await async_client.post(f"{BASE}/poll", json=flow)
    assert waiting.json() == {"status": "pending"}
    assert "no-store" in waiting.headers["cache-control"]
    await _no_writes()
    busy = await async_client.post(f"{BASE}/start", json={})
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "cursor_login_busy"
    assert approval.started == 1
    approval.approve.set()
    await approval.finished.wait()
    responses = await asyncio.gather(*(async_client.post(f"{BASE}/poll", json=flow) for _ in range(2)))
    complete = [res for res in responses if res.json().get("status") == "success"]
    assert len(complete) == 1
    body = complete[0].json()["result"]
    assert body["created"] is True and body["account"]["email"] == "owner@example.org"
    assert body["usage"]["planUsage"]["remaining"] == 400
    assert "no-store" in complete[0].headers["cache-control"]
    approval.verify.assert_awaited_once_with(api_key=KEY, allow_direct_egress=True)
    approval.exchange.assert_awaited_once_with(api_key=KEY, allow_direct_egress=True)
    approval.proof.assert_awaited_once_with(access_token=TOKEN, allow_direct_egress=True)
    approval.catalog.assert_awaited_once_with(api_key=KEY, allow_direct_egress=True)
    assert body["account"]["sourceSetup"]["models"] == ["cursor/browser-code"]
    replay = await async_client.post(f"{BASE}/poll", json=flow)
    assert replay.status_code == 404
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as session:
        (row,) = (await session.scalars(select(ProviderAccount))).all()
        assert row.provider_key == "cursor" and row.identity_subject == "cursor:user:42"
        assert TokenEncryptor().decrypt(row.access_token_encrypted) == TOKEN
        (event,) = (await session.scalars(select(AuditLog).where(AuditLog.target_type == "provider_account"))).all()
        assert event.action == "cursor_provider_account_onboarded"
        rendered = caplog.text + str(event.details) + replay.text + "".join(res.text for res in responses)
    assert all(value not in rendered for value in (KEY, TOKEN, flow["flowId"], URL))


async def test_second_session_cannot_claim_or_cancel(
    async_client: AsyncClient, app_instance: FastAPI, approval: Approval
) -> None:
    flow = await _start(async_client)
    async with AsyncClient(transport=ASGITransport(app=app_instance), base_url="http://testserver") as other:
        for action in ("poll", "cancel"):
            foreign = await other.post(f"{BASE}/{action}", json=flow)
            assert foreign.status_code == 404 and foreign.json()["error"]["code"] == "cursor_flow_not_found"
    async_client.cookies.set(DASHBOARD_SESSION_COOKIE, "different-session")
    assert (await async_client.post(f"{BASE}/poll", json=flow)).status_code == 404
    async_client.cookies.delete(DASHBOARD_SESSION_COOKIE)
    cancel = await async_client.post(f"{BASE}/cancel", json=flow)
    assert cancel.json() == {"status": "cancelled"} and approval.finished.is_set()
    approval.approve.set()
    assert (await async_client.post(f"{BASE}/poll", json=flow)).status_code == 404
    approval.verify.assert_not_awaited()
    await _no_writes()


@pytest.mark.parametrize("action", ["start", "poll", "cancel"])
@pytest.mark.parametrize("dependency", [require_dashboard_admin_access, require_dashboard_write_access])
async def test_auth_permission_gate(
    action: str, dependency: Callable[..., object], async_client: AsyncClient, app_instance: FastAPI, approval: Approval
) -> None:
    async def deny() -> None:
        raise DashboardPermissionError("Denied")

    app_instance.dependency_overrides[dependency] = deny
    body = {} if action == "start" else {"flowId": "a" * 43}
    response = await async_client.post(f"{BASE}/{action}", json=body)
    assert response.status_code == 403 and not approval.started
    await _no_writes()


async def test_rejects_unexpected_body_and_unsafe_provider_link(
    async_client: AsyncClient, approval: Approval, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    invalid = await async_client.post(f"{BASE}/start", json={"apiKey": KEY})
    assert invalid.status_code == 422 and not approval.started

    async def bad_link(announce: Callable[[str], None]) -> sdk.PersonalGrant:
        announce(f"https://untrusted.invalid/?code={KEY}")
        raise RuntimeError(TOKEN)

    monkeypatch.setattr(sdk, "login", bad_link)
    result = await async_client.post(f"{BASE}/start", json={})
    assert result.status_code == 502 and result.json()["error"]["code"] == "cursor_login_failed"
    assert all(value not in caplog.text + invalid.text + result.text for value in (KEY, TOKEN, "untrusted.invalid"))
    await _no_writes()


async def test_missing_runtime_only_affects_browser_login(
    async_client: AsyncClient, approval: Approval, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sdk, "login", AsyncMock(side_effect=sdk.CursorLoginUnavailable(KEY)))
    response = await async_client.post(f"{BASE}/start", json={})
    assert response.status_code == 503 and response.json()["error"]["code"] == "cursor_login_unavailable"
    assert KEY not in response.text
    assert (await async_client.post("/api/provider-accounts/cursor/onboard", json={"apiKey": KEY})).status_code == 200


async def test_expired_flow_reaps_helper_without_poll(
    async_client: AsyncClient, app_instance: FastAPI, approval: Approval
) -> None:
    app_instance.state.cursor_approvals = CursorApprovals(lifetime=0.1)
    flow = await _start(async_client)
    await asyncio.wait_for(approval.finished.wait(), timeout=2)
    assert (await async_client.post(f"{BASE}/poll", json=flow)).status_code == 404
    approval.verify.assert_not_awaited()
    await _no_writes()


async def test_shutdown_reaps_waiting_helper(
    async_client: AsyncClient, app_instance: FastAPI, approval: Approval
) -> None:
    flow = await _start(async_client)
    await app_instance.state.cursor_approvals.close()
    assert approval.finished.is_set()
    assert (await async_client.post(f"{BASE}/poll", json=flow)).status_code == 404
    assert (await async_client.post(f"{BASE}/start", json={})).status_code == 503
    await _no_writes()


@pytest.mark.parametrize("stage", ["proof", "catalog"])
@pytest.mark.parametrize("stop", ["cancel", "expiry"])
async def test_late_proof_cannot_write_after_stop(
    stage: str, stop: str, async_client: AsyncClient, app_instance: FastAPI, approval: Approval
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def held_proof(**_: object) -> cursor.CursorUsageSnapshot:
        entered.set()
        await release.wait()
        return cursor.CursorUsageSnapshot(plan_usage=cursor.CursorPlanUsage())

    if stop == "expiry":
        app_instance.state.cursor_approvals = CursorApprovals(lifetime=0.35)

    async def held_catalog(**_: object) -> tuple[str, ...]:
        entered.set()
        await release.wait()
        return ("browser-code",)

    if stage == "proof":
        approval.proof.side_effect = held_proof
    else:
        approval.catalog.side_effect = held_catalog
    flow = await _start(async_client)
    approval.approve.set()
    await approval.finished.wait()
    poll = asyncio.create_task(async_client.post(f"{BASE}/poll", json=flow))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert (await async_client.post(f"{BASE}/poll", json=flow)).json() == {"status": "pending"}
        if stop == "cancel":
            assert (await async_client.post(f"{BASE}/cancel", json=flow)).json() == {"status": "cancelled"}
        else:
            await asyncio.sleep(0.4)
    finally:
        release.set()
    result = await poll
    assert result.status_code == 404 and result.json()["error"]["code"] == "cursor_flow_not_found"
    await _no_writes()


async def test_rejected_proof_discards_flow_and_returns_safe_failure(
    async_client: AsyncClient, approval: Approval
) -> None:
    approval.proof.side_effect = cursor.CursorClientError("unauthenticated", "Cursor usage fetch failed")
    flow = await _start(async_client)
    approval.approve.set()
    await approval.finished.wait()
    response = await async_client.post(f"{BASE}/poll", json=flow)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "unauthenticated"
    assert (await async_client.post(f"{BASE}/poll", json=flow)).status_code == 404
    await _no_writes()
