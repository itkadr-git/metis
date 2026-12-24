from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, Mock

import pytest
from httpx import AsyncClient
from sqlalchemy import update

from app.core.auth.dependencies import require_dashboard_admin_access, require_dashboard_write_access
from app.core.clients.grok import GrokUpstreamError
from app.core.clients.grok_billing import GrokBillingSnapshot
from app.core.exceptions import DashboardPermissionError
from app.db.models import ApiKey, ProviderAccount
from app.db.session import SessionLocal
from app.modules.model_sources import grok_onboarding, grok_serving
from app.modules.proxy.service import ProxyService
from tests.integration.test_grok_client_catalog import _OTHER, _PRIVATE, _PUBLIC, _configure, _key
from tests.integration.test_grok_subscription_responses import RESPONSE_ID, _FakeRelay, _success_events
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.usefixtures("grok_pool")]
_URL = "/api/provider-accounts/grok/probe"


@pytest.fixture(autouse=True)
def no_codex(monkeypatch: pytest.MonkeyPatch):
    stub = Mock(side_effect=AssertionError("Probe reached Codex"))
    monkeypatch.setattr(ProxyService, "stream_responses", stub)
    monkeypatch.setattr(ProxyService, "stream_http_responses", stub)
    yield
    stub.assert_not_called()


@pytest.fixture
async def configured(async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> tuple[str, dict[str, object]]:
    billing = AsyncMock(side_effect=[None, GrokBillingSnapshot(plan="SuperGrok Heavy", used_percent=30)])
    monkeypatch.setattr(grok_onboarding, "get_grok_billing_snapshot", billing)
    source_id = await _configure(async_client, monkeypatch)
    billing.reset_mock(side_effect=True)
    billing.side_effect = AssertionError("Probe must use the stored billing observation")
    key_id, _ = await _key(async_client, "probe", assignedSourceIds=[source_id], allowedModels=[_PUBLIC])
    return source_id, {"accountKey": "second", "apiKeyId": key_id, "model": _PUBLIC, "confirmed": True}


async def test_probe_runs_once_on_the_named_owner(async_client, configured, fake_relay: _FakeRelay):
    _, body = configured
    fake_relay.events = _success_events()
    result = await async_client.post(_URL, json=body)
    assert result.status_code == 200
    report = result.json()
    assert set(report) == {
        "outcome",
        "probeId",
        "startedAt",
        "completedAt",
        "publicModel",
        "actualModel",
        "billing",
        "upstreamResponseId",
    }
    assert report["outcome"] == "success" and report["probeId"]
    assert datetime.fromisoformat(report["startedAt"]) <= datetime.fromisoformat(report["completedAt"])
    assert report["publicModel"] == _PUBLIC and report["actualModel"] == _PRIVATE
    assert report["upstreamResponseId"] == RESPONSE_ID
    assert report["billing"]["plan"] == "SuperGrok Heavy" and report["billing"]["usedPercent"] == 30
    assert "no-store" in result.headers["cache-control"]
    assert fake_relay.started == fake_relay.finished == 1
    (call,) = fake_relay.calls
    assert call.access_token == "fixture-second"
    assert call.payload == {"model": _PRIVATE, "input": "Reply with only OK.", "store": False, "stream": True}
    assert all(value not in result.text for value in ("hi from grok", call.access_token, call.payload["input"]))


@pytest.mark.parametrize(
    ("permission", "code"),
    [(require_dashboard_admin_access, "permission_denied"), (require_dashboard_write_access, "read_only_access")],
)
async def test_probe_requires_admin_and_write(async_client, app_instance, fake_relay, permission, code):
    async def deny():
        raise DashboardPermissionError(code=code)

    app_instance.dependency_overrides[permission] = deny
    try:
        result = await async_client.post(
            _URL, json={"accountKey": "second", "apiKeyId": "fixture", "model": _PUBLIC, "confirmed": True}
        )
    finally:
        app_instance.dependency_overrides.pop(permission)
    assert result.status_code == 403 and result.json()["error"]["code"] == code
    assert fake_relay.started == 0


@pytest.mark.parametrize("confirmed", [None, False, 1, "true"])
async def test_probe_requires_explicit_boolean_confirmation(async_client, configured, fake_relay, confirmed):
    _, body = configured
    if confirmed is None:
        body.pop("confirmed")
    else:
        body["confirmed"] = confirmed
    result = await async_client.post(_URL, json=body)
    assert result.status_code == 422 and result.json()["error"]["code"] == "validation_error"
    assert fake_relay.started == 0


@pytest.mark.parametrize(
    ("case", "status", "code"),
    [
        ("inactive", 409, "account_inactive"),
        ("missing", 404, "provider_account_not_found"),
        ("unassigned", 403, "model_source_not_assigned"),
        ("enforced", 403, "model_not_allowed"),
        ("allowlist", 403, "model_not_allowed"),
        ("unconfirmed_model", 403, "model_not_allowed"),
        ("codex_model", 403, "model_not_allowed"),
        ("unknown_key", 403, "invalid_api_key"),
        ("disabled_key", 403, "invalid_api_key"),
        ("expired_key", 403, "invalid_api_key"),
    ],
)
async def test_probe_refuses_ineligible_requests(async_client, configured, fake_relay, case, status, code):
    source_id, body = configured
    if case == "inactive":
        changed = await async_client.post("/api/provider-accounts/grok/second/state", json={"state": "paused"})
        assert changed.status_code == 200
    elif case == "missing":
        body["accountKey"] = "missing"
    elif case in {"unassigned", "enforced", "allowlist"}:
        policies = {
            "unassigned": {},
            "enforced": {"assignedSourceIds": [source_id], "enforcedModel": _OTHER},
            "allowlist": {"assignedSourceIds": [source_id], "allowedModels": [_OTHER]},
        }
        body["apiKeyId"], _ = await _key(async_client, case, **policies[case])
    elif case in {"disabled_key", "expired_key"}:
        fields = {"is_active": False} if case == "disabled_key" else {"expires_at": datetime(2000, 1, 1)}
        async with SessionLocal() as session:
            await session.execute(update(ApiKey).where(ApiKey.id == body["apiKeyId"]).values(**fields))
            await session.commit()
    elif case == "unknown_key":
        body["apiKeyId"] = "missing"
    else:
        body["model"] = "grok/unsupported" if case == "unconfirmed_model" else "gpt-5"
    result = await async_client.post(_URL, json=body)
    assert result.status_code == status and result.json()["error"]["code"] == code
    assert fake_relay.started == 0


async def test_probe_rejects_replaced_grant_without_spillover(async_client, configured, fake_relay, monkeypatch):
    _, body = configured
    real_open = grok_serving.open_grok_source_stream

    async def replace_grant(payload, **kwargs):
        # Change only ciphertext to prove the generation fence also checks the digest.
        async with SessionLocal() as session:
            await session.execute(
                update(ProviderAccount)
                .where(ProviderAccount.provider_key == "grok", ProviderAccount.account_key == "second")
                .values(access_token_encrypted=b"replaced-fixture-ciphertext")
            )
            await session.commit()
        return await real_open(payload, **kwargs)

    monkeypatch.setattr(grok_serving, "open_grok_source_stream", replace_grant)
    result = await async_client.post(_URL, json=body)
    assert result.status_code == 200
    assert result.json()["outcome"] == "error" and result.json()["errorCode"] == "grok_owner_unavailable"
    assert fake_relay.started == 0


async def test_probe_sanitizes_upstream_failure(async_client, configured, fake_relay):
    _, body = configured
    fake_relay.error = GrokUpstreamError(
        "rate_limited", "private https://user:secret@example.invalid Grok failure", 429
    )
    result = await async_client.post(_URL, json=body)
    assert result.status_code == 200
    report = result.json()
    assert report["outcome"] == "error" and report["errorCode"] == "grok_rate_limited"
    assert report["probeId"] and report["completedAt"] and report["actualModel"] == _PRIVATE
    assert "upstreamResponseId" not in report
    assert all(text not in result.text for text in ("example.invalid", "secret", "private", "Grok failure"))
    assert fake_relay.started == fake_relay.finished == 1
