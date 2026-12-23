"""Exercise the grant boundary after selection, before Grok egress."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import SQLAlchemyError

from app.core.clients import grok
from app.core.crypto import TokenEncryptor
from app.core.utils.time import utcnow
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import GROK_PROVIDER
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.model_sources import grok_serving
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import _AsgiStream, _enable_api_key_auth
from tests.integration.test_grok_client_catalog import _SYNC, _key, _onboard
from tests.integration.test_grok_route_failures import _install_transport
from tests.integration.test_grok_subscription_responses import (
    GROK_ACCOUNT_KEY,
    PUBLIC_MODEL,
    UPSTREAM_MODEL,
    _app,
    _create_grok_source,
    _FakeRelay,
    _request_body,
    _reservations,
    _seed_grok_account,
    _source_rows,
    _success_events,
)
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool

pytestmark = pytest.mark.integration
_ACCOUNT = f"/api/provider-accounts/grok/{GROK_ACCOUNT_KEY}"
_PRIVATE = "private-grant-check-detail"


async def _change_grant(client: AsyncClient, inventory: AsyncMock, change: str) -> None:
    if change in ("paused", "reauth_required"):
        result = await client.post(f"{_ACCOUNT}/state", json={"state": change})
        assert result.status_code == 200 and result.json()["account"]["state"] == change
    elif change == "delete":
        assert (await client.delete(_ACCOUNT)).status_code == 200
    elif change == "replace":
        # Replacement followed by successful discovery leaves the same identity and model usable.
        await _onboard(client, GROK_ACCOUNT_KEY)
    elif change in ("expire", "same-timestamp"):
        async with SessionLocal() as session:
            repo = ProviderAccountRepository(session, TokenEncryptor())
            row = await repo.get(GROK_PROVIDER.key, GROK_ACCOUNT_KEY)
            assert row is not None
            if change == "expire":
                row.access_expires_at = utcnow() - timedelta(seconds=1)
                await session.commit()
            else:
                await repo.upsert(
                    repo.to_snapshot(row),
                    access_token="replacement-fixture",
                    refresh_token="refresh-fixture",
                    last_refresh=row.last_refresh,
                )
    else:
        if change == "remove-model":
            inventory.return_value = [grok.GrokModelInfo("replacement", "Alternate")]
        else:
            status = 403 if change == "revoke" else 503
            inventory.side_effect = grok.GrokUpstreamError(f"http_{status}", _PRIVATE, status)
        result = await client.post(_SYNC, json={"accountKey": GROK_ACCOUNT_KEY})
        expected = {"remove-model": "configured", "revoke": "reauth_required", "transient": "catalog_unavailable"}
        assert result.status_code == 200 and result.json()["status"] == expected[change]


_ROUTES = pytest.mark.parametrize(
    ("route", "stream", "transport"),
    [("/v1/responses", False, "http"), ("/backend-api/codex/responses/", True, "auto")],
)


@_ROUTES
@pytest.mark.parametrize(
    "change",
    [
        "paused",
        "reauth_required",
        "delete",
        "replace",
        "same-timestamp",
        "expire",
        "remove-model",
        "revoke",
        "transient",
    ],
)
async def test_grok_rechecks_selected_grant_after_egress_wait(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    change: str,
    route: str,
    stream: bool,
    transport: str,
) -> None:
    await _enable_api_key_auth(async_client)
    _install_transport(monkeypatch, transport)
    inventory = AsyncMock(return_value=[grok.GrokModelInfo(UPSTREAM_MODEL, "Test")])
    monkeypatch.setattr(grok, "list_grok_models", inventory)
    manual = change in ("same-timestamp", "expire")
    if manual:
        await _seed_grok_account()
        source_id = await _create_grok_source(async_client)
    else:
        source_id = await _onboard(async_client, GROK_ACCOUNT_KEY)
    key_id, headers = await _key(async_client, "pending", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    fake_relay.events = _success_events()
    entered, resume = asyncio.Event(), asyncio.Event()
    release = Mock(wraps=grok_pool.release)
    monkeypatch.setattr(grok_pool, "release", release)

    async def delayed_route(*args: object, **kwargs: object) -> None:
        entered.set()
        await resume.wait()

    body = _request_body(stream=stream)
    with monkeypatch.context() as checks:
        checks.setattr(grok_serving, "resolve_upstream_route", delayed_route)
        async with asyncio.timeout(12), asyncio.TaskGroup() as group:
            pending = group.create_task(async_client.post(route, headers=headers, json=body))
            await entered.wait()
            try:
                assert not fake_relay.calls and get_source_bulkhead().in_flight(source_id) == 1
                await _change_grant(async_client, inventory, change)
            finally:
                resume.set()
    response = pending.result()
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert _PRIVATE not in response.text and GROK_ACCOUNT_KEY not in response.text
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY) == timedelta(0)
    if change == "transient":
        assert response.status_code == 200 and "hi from grok" in response.text
        assert fake_relay.started == fake_relay.finished == 1
        assert [r.status for r in await _reservations(key_id)] == ["finalized"]
        return
    assert (response.status_code, fake_relay.started) == (503, 0)
    assert response.json()["error"]["code"] == "grok_account_changed"
    assert release.call_count == 1
    assert [r.status for r in await _reservations(key_id)] == ["released"]
    (refusal,) = await _source_rows(source_id)
    assert (refusal.status, refusal.error_code, refusal.upstream_status_code) == ("error", "grok_account_changed", None)
    inventory.side_effect = None
    inventory.return_value = [grok.GrokModelInfo(UPSTREAM_MODEL, "Test")]
    if manual:
        await _seed_grok_account()
    elif change != "replace":
        if change in ("paused", "reauth_required"):
            assert (await async_client.post(f"{_ACCOUNT}/state", json={"state": "active"})).status_code == 200
        assert await _onboard(async_client, GROK_ACCOUNT_KEY) == source_id
    fresh = await async_client.post(route, headers=headers, json=body)
    assert fresh.status_code == 200 and PUBLIC_MODEL in fresh.text
    assert fake_relay.started == fake_relay.finished == 1
    assert sorted(r.status for r in await _reservations(key_id)) == ["finalized", "released"]


@_ROUTES
@pytest.mark.parametrize("stage", ["selection", "recheck", "disconnect"])
async def test_grok_lookup_failure_or_disconnect_releases_without_egress(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    caplog: pytest.LogCaptureFixture,
    stage: str,
    route: str,
    stream: bool,
    transport: str,
) -> None:
    await _enable_api_key_auth(async_client)
    _install_transport(monkeypatch, transport)
    monkeypatch.setattr(grok, "list_grok_models", AsyncMock(return_value=[grok.GrokModelInfo(UPSTREAM_MODEL, "Test")]))
    source_id = await _onboard(async_client, GROK_ACCOUNT_KEY)
    key_id, headers = await _key(async_client, "lookup", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    release = Mock(wraps=grok_pool.release)
    monkeypatch.setattr(grok_pool, "release", release)
    fake_relay.events = _success_events()
    body = _request_body(stream=stream)
    app = _app(async_client)
    with monkeypatch.context() as checks:
        if stage == "disconnect":
            entered = asyncio.Event()

            async def hold_check(*args: object, **kwargs: object) -> bool:
                entered.set()
                return await asyncio.Event().wait()

            checks.setattr(ProviderAccountRepository, "serving_grant_is_current", hold_check)
            request = _AsgiStream(app=app, path=route, headers=headers, body=json.dumps(body).encode())
            async with asyncio.timeout(10), asyncio.TaskGroup() as group:
                group.create_task(request.run())
                await entered.wait()
                assert get_source_bulkhead().in_flight(source_id) == 1
                request.disconnect()
            assert [row.status for row in await _source_rows(source_id)] == ["cancelled"]
        else:
            method = "list_for_model" if stage == "selection" else "serving_grant_is_current"
            failure = SQLAlchemyError(_PRIVATE) if stage == "selection" else RuntimeError(_PRIVATE)
            lookup = AsyncMock(side_effect=failure)
            checks.setattr(ProviderAccountRepository, method, lookup)
            async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://testserver"
            ) as client:
                response = await client.post(route, headers=headers, json=body)
            lookup.assert_awaited_once()
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "model_source_lookup_unavailable"
            (row,) = await _source_rows(source_id)
            assert (row.status, row.error_code, row.upstream_status_code) == (
                "error",
                "model_source_lookup_unavailable",
                None,
            )
            assert (
                _PRIVATE not in response.text
                and _PRIVATE not in (row.error_message or "")
                and _PRIVATE not in caplog.text
            )

    assert release.call_count == (0 if stage == "selection" else 1)
    assert not fake_relay.calls and get_source_bulkhead().in_flight(source_id) == 0
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, GROK_ACCOUNT_KEY) == timedelta(0)
    assert [r.status for r in await _reservations(key_id)] == ["released"]
    fresh = await async_client.post(route, headers=headers, json=body)
    assert fresh.status_code == 200 and "hi from grok" in fresh.text
    assert fake_relay.started == fake_relay.finished == 1
    assert sorted(r.status for r in await _reservations(key_id)) == ["finalized", "released"]
