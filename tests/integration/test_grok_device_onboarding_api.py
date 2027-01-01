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
import app.modules.model_sources.grok_onboarding as grok_onboarding
from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_write_access,
)
from app.core.clients import grok
from app.core.clients.grok_billing import GrokBillingSnapshot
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
from app.db.models import (
    AuditLog,
    ModelSource,
    ProviderAccount,
    ProviderAccountBillingSnapshot,
    ProviderAccountModelCapability,
)
from app.db.session import SessionLocal

pytestmark = pytest.mark.integration

START_URL = "/api/provider-accounts/grok/auth/start"
POLL_URL = "/api/provider-accounts/grok/auth/poll"
STATUS_URL = "/api/provider-accounts/grok/auth/status"
SYNC_URL = "/api/provider-accounts/grok/auth/sync"
CATALOG_ID = "grok-test-observed"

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
        self.catalog_calls = 0
        self.models = [grok.GrokModelInfo(CATALOG_ID, "Observed", context_window=8192)]
        self.catalog_error: Exception | None = None

    async def list_models(self, **kwargs: Any) -> list[grok.GrokModelInfo]:
        self.catalog_calls += 1
        assert kwargs["access_token"]
        assert kwargs["allow_direct_egress"] is (kwargs["route"] is None)
        if self.catalog_error:
            raise self.catalog_error
        return self.models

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
    monkeypatch.setattr(grok, "list_grok_models", fake.list_models)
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


async def _stored_grok_sources() -> list[ModelSource]:
    async with SessionLocal() as session:
        result = await session.execute(select(ModelSource).where(ModelSource.kind == "grok_subscription"))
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
    sources = await _stored_grok_sources()
    assert len(sources) == 1
    assert sources[0].is_enabled is True
    assert sources[0].supports_responses is True
    assert sources[0].api_key_encrypted is None
    assert [
        (model.model, model.is_enabled, json.loads(model.raw_metadata_json or "{}")) for model in sources[0].models
    ] == [(f"grok/{CATALOG_ID}", True, {"upstream_model": CATALOG_ID})]
    setup = success["sourceSetup"]
    assert setup["status"] == "configured"
    assert setup["sourceId"] == sources[0].id
    assert setup["models"] == [f"grok/{CATALOG_ID}"]
    assert setup["lastSuccessAt"]
    assert sources[0].models[0].context_window == 8192
    assert (await async_client.get("/api/provider-accounts")).json()["accounts"][0]["sourceSetup"] == setup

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
    assert repeat["sourceSetup"] == setup
    assert fake_xai.catalog_calls == 1
    assert len(await _audit_rows()) == 1
    assert len(await _stored_grok_rows()) == 1

    for secret in PLAINTEXT_SECRETS:
        assert secret not in caplog.text


async def _sync(client: AsyncClient, key: str = SUBJECT) -> dict[str, Any]:
    response = await client.post(SYNC_URL, json={"accountKey": key})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_catalog_failure_recovers_without_repeating_oauth(
    async_client: AsyncClient, fake_xai: _FakeXaiClient, caplog
):
    flow = str((await _start(async_client))["flowId"])
    fake_xai.poll_results.append(_success_tokens())
    fake_xai.catalog_error = grok.GrokUpstreamError("transport_error", "sensitive fixture")
    result = await _poll(async_client, flow)
    assert result["status"] == "success"
    assert result["sourceSetup"] == {
        "status": "catalog_unavailable",
        "sourceId": None,
        "models": [],
        "lastSuccessAt": None,
    }
    assert await _stored_grok_sources() == []
    assert await _poll(async_client, flow) == result
    assert fake_xai.catalog_calls == 1
    fake_xai.catalog_error = None
    setup = await _sync(async_client)
    assert setup["status"] == "configured"
    assert setup["models"] == [f"grok/{CATALOG_ID}"]
    assert fake_xai.catalog_calls == 2
    assert len(fake_xai.poll_kwargs) == 1
    assert len(await _stored_grok_rows()) == len(await _stored_grok_sources()) == 1
    fake_xai.catalog_error = grok.GrokUpstreamError("http_503", "sensitive fixture", 503)
    failed = await _sync(async_client)
    assert failed == {**setup, "status": "catalog_unavailable"}
    assert (await async_client.get("/api/provider-accounts")).json()["accounts"][0]["sourceSetup"] == failed
    audits = await _audit_rows("grok_provider_catalog_synced")
    assert len(audits) == 2
    assert "sensitive fixture" not in str([result, failed, caplog.text, *map(_details, audits)])


@pytest.mark.asyncio
async def test_sync_keeps_account_catalogs_independent_and_preserves_last_success(
    async_client: AsyncClient, fake_xai: _FakeXaiClient, monkeypatch: pytest.MonkeyPatch
):
    second_payload = {
        **MANUAL_ONBOARD_PAYLOAD,
        "accountKey": "second-key",
        "identitySubject": "second-subject",
        "accessToken": "second-access-secret",
        "refreshToken": "second-refresh-secret",
    }
    for payload in (MANUAL_ONBOARD_PAYLOAD, second_payload):
        assert (await async_client.post(ONBOARD_URL, json=payload)).status_code == 200

    models = {
        "manual-access-secret": [grok.GrokModelInfo("alpha", "Alpha")],
        "second-access-secret": [grok.GrokModelInfo("beta", "Beta")],
    }
    unavailable = False

    async def account_catalog(**kwargs: Any) -> list[grok.GrokModelInfo]:
        access_token = kwargs["access_token"]
        if unavailable and access_token == "second-access-secret":
            raise grok.GrokUpstreamError("http_503", "sensitive fixture", 503)
        return models[access_token]

    billing = {
        "manual-access-secret": GrokBillingSnapshot(
            plan="SuperGrok", monthly_limit_cents=15000, usage_percent=10, used_percent=20
        ),
        "second-access-secret": GrokBillingSnapshot(
            plan="SuperGrok Heavy", monthly_limit_cents=150000, usage_percent=30, used_percent=40
        ),
    }

    async def account_billing(**kwargs: Any) -> GrokBillingSnapshot:
        return billing[kwargs["access_token"]]

    monkeypatch.setattr(grok, "list_grok_models", account_catalog)
    monkeypatch.setattr(grok_onboarding, "get_grok_billing_snapshot", account_billing)
    assert (await _sync(async_client, "manual-key"))["models"] == ["grok/alpha"]
    assert (await _sync(async_client, "second-key"))["models"] == ["grok/beta"]

    accounts = (await async_client.get("/api/provider-accounts?provider=grok")).json()["accounts"]
    setups = {row["accountKey"]: row["sourceSetup"] for row in accounts}
    assert setups["manual-key"]["models"] == ["grok/alpha"]
    assert setups["second-key"]["models"] == ["grok/beta"]
    assert setups["manual-key"]["billing"]["plan"] == "SuperGrok"
    assert setups["manual-key"]["billing"]["usagePercent"] == 10
    assert setups["second-key"]["billing"]["plan"] == "SuperGrok Heavy"
    assert setups["second-key"]["billing"]["monthlyLimitCents"] == 150000
    (source,) = await _stored_grok_sources()
    assert {row.model for row in source.models} == {"grok/alpha", "grok/beta"}

    unavailable = True
    failed = await _sync(async_client, "second-key")
    assert failed["status"] == "catalog_unavailable" and failed["models"] == ["grok/beta"]
    accounts = (await async_client.get("/api/provider-accounts?provider=grok")).json()["accounts"]
    setups = {row["accountKey"]: row["sourceSetup"] for row in accounts}
    assert setups["manual-key"]["models"] == ["grok/alpha"]
    assert setups["second-key"]["models"] == ["grok/beta"]
    assert setups["manual-key"]["billing"]["plan"] == "SuperGrok"
    assert setups["second-key"]["billing"]["plan"] == "SuperGrok Heavy"
    async with SessionLocal() as session:
        capabilities = await session.execute(
            select(ProviderAccountModelCapability.account_key, ProviderAccountModelCapability.upstream_model)
        )
        assert set(capabilities.all()) == {("manual-key", "alpha"), ("second-key", "beta")}


@pytest.mark.asyncio
async def test_sync_merges_billing_windows_and_preserves_snapshot_after_failure(
    async_client: AsyncClient, fake_xai: _FakeXaiClient, monkeypatch: pytest.MonkeyPatch
):
    assert (await async_client.post(ONBOARD_URL, json=MANUAL_ONBOARD_PAYLOAD)).status_code == 200
    current = GrokBillingSnapshot(
        plan="SuperGrok",
        monthly_limit_cents=15000,
        used_cents=3000,
        used_percent=20,
        usage_percent=10,
        period_start="2026-01-01",
        period_end="2026-01-07",
    )

    billing_calls = 0

    async def billing(**_kwargs: Any) -> GrokBillingSnapshot:
        nonlocal billing_calls
        billing_calls += 1
        return current

    monkeypatch.setattr(grok_onboarding, "get_grok_billing_snapshot", billing)
    initial = await _sync(async_client, "manual-key")
    assert initial["billing"]["plan"] == "SuperGrok"
    assert initial["billing"]["usagePercent"] == 10
    assert initial["billing"]["observedAt"]

    current = GrokBillingSnapshot(
        plan="SuperGrok Heavy",
        monthly_limit_cents=150000,
        used_cents=30000,
        used_percent=20,
        partial=True,
        failed_windows=("weekly",),
    )
    changed = await _sync(async_client, "manual-key")
    assert changed["billing"]["plan"] == "SuperGrok Heavy"
    assert changed["billing"]["monthlyLimitCents"] == 150000
    assert changed["billing"]["usagePercent"] == 10
    assert changed["billing"]["periodEnd"] == "2026-01-07"
    assert changed["billing"]["partial"] is True
    assert changed["billing"]["failedWindows"] == ["weekly"]
    preview = await async_client.post(f"{SYNC_URL}/preview", json={"accountKey": "manual-key"})
    assert preview.status_code == 200 and billing_calls == 2
    accounts = (await async_client.get("/api/provider-accounts?provider=grok")).json()["accounts"]
    assert accounts[0]["sourceSetup"]["billing"] == changed["billing"]

    async def unavailable(**_kwargs: Any) -> GrokBillingSnapshot:
        raise grok.GrokUpstreamError("http_503", "sensitive fixture", 503)

    monkeypatch.setattr(grok_onboarding, "get_grok_billing_snapshot", unavailable)
    failed = await _sync(async_client, "manual-key")
    assert failed["status"] == "configured" and failed["models"] == [f"grok/{CATALOG_ID}"]
    assert failed["billing"] == {**changed["billing"], "historical": True}
    assert "sensitive fixture" not in str(failed)
    async with SessionLocal() as session:
        rows = await session.execute(select(ProviderAccountBillingSnapshot.snapshot_json))
        payload = rows.scalar_one()
        assert "manual-access-secret" not in payload
        assert "manual-refresh-secret" not in payload
        assert "sensitive fixture" not in payload


@pytest.mark.asyncio
async def test_late_billing_cannot_replace_a_newer_snapshot(
    async_client: AsyncClient, fake_xai: _FakeXaiClient, monkeypatch: pytest.MonkeyPatch
):
    assert (await async_client.post(ONBOARD_URL, json=MANUAL_ONBOARD_PAYLOAD)).status_code == 200
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def delayed_billing(**_kwargs: Any) -> GrokBillingSnapshot:
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await release.wait()
            return GrokBillingSnapshot(plan="SuperGrok", monthly_limit_cents=15000)
        return GrokBillingSnapshot(plan="SuperGrok Heavy", monthly_limit_cents=150000)

    monkeypatch.setattr(grok_onboarding, "get_grok_billing_snapshot", delayed_billing)
    async with asyncio.TaskGroup() as group:
        late = group.create_task(_sync(async_client, "manual-key"))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            current = await _sync(async_client, "manual-key")
            assert current["billing"]["plan"] == "SuperGrok Heavy"
        finally:
            release.set()
    assert late.result()["status"] == "superseded"
    accounts = (await async_client.get("/api/provider-accounts?provider=grok")).json()["accounts"]
    assert accounts[0]["sourceSetup"]["billing"]["plan"] == "SuperGrok Heavy"
    assert accounts[0]["sourceSetup"]["billing"]["monthlyLimitCents"] == 150000


@pytest.mark.asyncio
async def test_sync_requires_a_stored_grok_account(async_client: AsyncClient, fake_xai: _FakeXaiClient):
    assert (await async_client.post(SYNC_URL, json={"accountKey": "   "})).status_code == 422
    assert (await async_client.post(SYNC_URL, json={"accountKey": "unknown"})).status_code == 404
    assert fake_xai.catalog_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_sync_auth_failure_drops_grant_but_preserves_last_success(
    async_client: AsyncClient, fake_xai: _FakeXaiClient, status: int
):
    assert (await async_client.post(ONBOARD_URL, json=MANUAL_ONBOARD_PAYLOAD)).status_code == 200
    before = await _sync(async_client, "manual-key")
    fake_xai.catalog_error = grok.GrokUpstreamError(f"http_{status}", "sensitive fixture", status)
    failure = await _sync(async_client, "manual-key")
    assert failure["status"] == "reauth_required"
    assert failure["lastSuccessAt"] == before["lastSuccessAt"]
    assert failure["models"] == []
    assert "sensitive fixture" not in str(failure)


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 2])
async def test_sync_preserves_manual_sources(async_client: AsyncClient, fake_xai: _FakeXaiClient, count: int):
    assert (await async_client.post(ONBOARD_URL, json=MANUAL_ONBOARD_PAYLOAD)).status_code == 200
    async with SessionLocal() as session:
        for index in range(count):
            session.add(
                ModelSource(
                    id=f"manual-{index}",
                    name="Custom",
                    kind="grok_subscription",
                    base_url="https://cli-chat-proxy.grok.com/v1",
                    supports_responses=True,
                )
            )
        await session.commit()
    assert (await _sync(async_client, "manual-key"))["status"] == "review_required"
    sources = await _stored_grok_sources()
    assert len(sources) == count
    assert all(s.name == "Custom" and not s.models for s in sources)


@pytest.mark.asyncio
async def test_managed_sync_respects_disabled_source_and_operator_metadata(
    async_client: AsyncClient, fake_xai: _FakeXaiClient
):
    assert (await async_client.post(ONBOARD_URL, json=MANUAL_ONBOARD_PAYLOAD)).status_code == 200
    source_id = (await _sync(async_client, "manual-key"))["sourceId"]
    async with SessionLocal() as session:
        source = await session.get(ModelSource, source_id)
        assert source is not None
        source.models[0].display_name = "Custom"
        source.models[0].input_per_1m = 12.5
        source.models[0].is_enabled = False
        await session.commit()
    fake_xai.models.append(grok.GrokModelInfo("second", "Second"))
    assert (await _sync(async_client, "manual-key"))["models"] == ["grok/second"]
    async with SessionLocal() as session:
        source = await session.get(ModelSource, source_id)
        assert source is not None
        original = next(m for m in source.models if m.model == f"grok/{CATALOG_ID}")
        assert (original.display_name, original.input_per_1m, original.is_enabled) == ("Custom", 12.5, False)
        source.is_enabled = False
        await session.commit()
    fake_xai.models.append(grok.GrokModelInfo("third", "Third"))
    assert (await _sync(async_client, "manual-key"))["status"] == "source_disabled"
    stored = (await _stored_grok_sources())[0]
    assert not stored.is_enabled and len(stored.models) == 2


@pytest.mark.asyncio
async def test_account_pause_wins_over_reauthorization(async_client: AsyncClient, fake_xai: _FakeXaiClient):
    assert (
        await async_client.post(ONBOARD_URL, json={**MANUAL_ONBOARD_PAYLOAD, "accountKey": SUBJECT})
    ).status_code == 200
    async with SessionLocal() as session:
        row = await session.get(ProviderAccount, ("grok", SUBJECT))
        assert row is not None
        row.state = "paused"
        await session.commit()
    flow = str((await _start(async_client))["flowId"])
    fake_xai.poll_results.append(_success_tokens())
    result = await _poll(async_client, flow)
    assert result["status"] == "success" and result["account"]["state"] == "paused"
    assert result["sourceSetup"]["status"] == "account_inactive"
    assert (await _sync(async_client))["status"] == "account_inactive"
    assert fake_xai.catalog_calls == 0 and not await _stored_grok_sources()


@pytest.mark.asyncio
@pytest.mark.parametrize("replace_grant", [True, False])
async def test_late_catalog_cannot_publish_stale_models(
    async_client: AsyncClient, fake_xai: _FakeXaiClient, monkeypatch: pytest.MonkeyPatch, replace_grant: bool
):
    assert (await async_client.post(ONBOARD_URL, json=MANUAL_ONBOARD_PAYLOAD)).status_code == 200
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed_catalog(**kwargs: Any) -> list[grok.GrokModelInfo]:
        if started.is_set():
            return await fake_xai.list_models(**kwargs)
        started.set()
        await release.wait()
        return [grok.GrokModelInfo("stale", "Stale")]

    monkeypatch.setattr(grok, "list_grok_models", delayed_catalog)
    async with asyncio.TaskGroup() as group:
        late = group.create_task(_sync(async_client, "manual-key"))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            if replace_grant:
                replacement = {**MANUAL_ONBOARD_PAYLOAD, "accessToken": "replaced-fixture"}
                assert (await async_client.post(ONBOARD_URL, json=replacement)).status_code == 200
            else:
                assert (await _sync(async_client, "manual-key"))["status"] == "configured"
        finally:
            release.set()
    assert late.result()["status"] == "superseded"
    setup = (await async_client.get("/api/provider-accounts")).json()["accounts"][0]["sourceSetup"]
    if replace_grant:
        assert not await _stored_grok_sources()
        assert setup["status"] == "not_synced"
    else:
        assert setup["models"] == [f"grok/{CATALOG_ID}"]
        assert [m.model for m in (await _stored_grok_sources())[0].models] == setup["models"]


@pytest.mark.asyncio
async def test_cancel_during_catalog_preserves_login_and_releases_other_flows(
    async_client: AsyncClient, fake_xai: _FakeXaiClient, monkeypatch: pytest.MonkeyPatch
):
    started = asyncio.Event()
    flow = str((await _start(async_client))["flowId"])
    fake_xai.poll_results.append(_success_tokens())

    async def hold(**kwargs: Any) -> list[grok.GrokModelInfo]:
        started.set()
        await asyncio.Event().wait()
        return []

    monkeypatch.setattr(grok, "list_grok_models", hold)
    async with asyncio.TaskGroup() as group:
        poll = group.create_task(_poll(async_client, flow))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            other = await asyncio.wait_for(_start(async_client), timeout=3)
            assert other["flowId"] != flow
            rows = (await async_client.get("/api/provider-accounts")).json()["accounts"]
            assert rows[0]["sourceSetup"]["status"] == "syncing"
        finally:
            poll.cancel()
    assert poll.cancelled()
    monkeypatch.setattr(grok, "list_grok_models", fake_xai.list_models)
    again = await _poll(async_client, flow)
    assert again["status"] == "success" and again["sourceSetup"]["status"] == "setup_failed"
    assert len(fake_xai.poll_kwargs) == 1 and fake_xai.catalog_calls == 0
    rows = (await async_client.get("/api/provider-accounts")).json()["accounts"]
    assert rows[0]["sourceSetup"]["status"] == "setup_failed"
    assert (await _sync(async_client))["status"] == "configured"
    assert len(await _audit_rows()) == 1


@pytest.mark.asyncio
async def test_expired_access_claim_never_uses_an_id_token_lifetime(
    async_client: AsyncClient, fake_xai: _FakeXaiClient
):
    flow = str((await _start(async_client))["flowId"])
    fake_xai.poll_results.append(
        XaiTokens(
            access_token=_jwt({"sub": SUBJECT, "exp": 946684800}),
            refresh_token=REFRESH_TOKEN,
            expires_at=None,
            scope=None,
            id_token=_jwt({"sub": SUBJECT, "exp": 4070908800}),
        )
    )
    result = await _poll(async_client, flow)
    assert result["status"] == "success" and result["sourceSetup"]["status"] == "reauth_required"
    assert (await _sync(async_client))["status"] == "reauth_required"
    assert fake_xai.catalog_calls == 0 and not await _stored_grok_sources()


@pytest.mark.asyncio
async def test_catalog_route_failure_never_uses_direct_egress(
    async_client: AsyncClient, fake_xai: _FakeXaiClient, monkeypatch: pytest.MonkeyPatch
):
    from app.core.upstream_proxy import UpstreamProxyRouteError
    from app.modules.model_sources import grok_onboarding

    async def unavailable(*args: Any, **kwargs: Any) -> None:
        assert kwargs["scope"] == "service" and kwargs["account_id"] is None
        raise UpstreamProxyRouteError("pool_unavailable")

    monkeypatch.setattr(grok_onboarding, "resolve_upstream_route", unavailable)
    flow = str((await _start(async_client))["flowId"])
    fake_xai.poll_results.append(_success_tokens())
    result = await _poll(async_client, flow)
    assert result["status"] == "success" and result["sourceSetup"]["status"] == "catalog_unavailable"
    assert fake_xai.catalog_calls == 0 and not await _stored_grok_sources()


@pytest.mark.asyncio
async def test_poll_success_prefers_id_token_identity(async_client: AsyncClient, fake_xai: _FakeXaiClient):
    started = await _start(async_client)
    fake_xai.poll_results.append(
        XaiTokens(
            access_token=_jwt({"sub": "access-subject", "email": "access@example.com", "name": "Access"}),
            refresh_token=REFRESH_TOKEN,
            expires_at=None,
            scope=None,
            id_token=_jwt({"sub": SUBJECT, "email": SUBJECT_EMAIL, "name": SUBJECT_NAME}),
        )
    )

    success = await _poll(async_client, str(started["flowId"]))

    assert success["status"] == "success"
    assert success["account"]["accountKey"] == SUBJECT
    assert success["account"]["email"] == SUBJECT_EMAIL
    assert success["account"]["displayName"] == SUBJECT_NAME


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
    assert fake_xai.catalog_calls == 1
    assert responses[0].json()["sourceSetup"] == responses[1].json()["sourceSetup"]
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
async def test_unknown_flow_id_and_restart_loss_answer_not_found(async_client: AsyncClient, fake_xai: _FakeXaiClient):
    missing = await async_client.post(POLL_URL, json={"flowId": "does-not-exist"})
    assert missing.status_code == 404, missing.text
    assert missing.json()["error"]["code"] == "grok_flow_not_found"

    started = await _start(async_client)
    await grok_auth._GROK_DEVICE_FLOW_STORE.reset()
    lost = await async_client.get(STATUS_URL, params={"flowId": started["flowId"]})
    assert lost.status_code == 404, lost.text
    assert lost.json()["error"]["code"] == "grok_flow_not_found"
    assert len(fake_xai.start_kwargs) == 1 and not fake_xai.poll_kwargs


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
        sync = await async_client.post(SYNC_URL, json={"accountKey": "unknown"})
        assert sync.status_code == 403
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
        sync = await async_client.post(SYNC_URL, json={"accountKey": "unknown"})
        assert sync.status_code == 403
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
