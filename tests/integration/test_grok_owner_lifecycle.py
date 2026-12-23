"""Exercise ownership expiry, cancellations and cooldown through Grok Responses."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient

from app.core.clients import grok
from app.core.crypto import TokenEncryptor
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import GROK_PROVIDER
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.model_sources import grok_serving
from app.modules.model_sources.grok_ownership import GrokStateIndex
from app.modules.proxy import grok_session
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import _AsgiStream
from tests.integration.test_grok_client_catalog import _PUBLIC, _configure, _key
from tests.integration.test_grok_json_failures import _RelayHold
from tests.integration.test_grok_state_ownership import _BLOCK, _NATIVE, _V1, _assert_refused, _events, _issue, _replay
from tests.integration.test_grok_subscription_responses import (
    _app,
    _FakeRelay,
    _request_body,
    _reservations,
    _source_rows,
    _success_events,
)
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.unit.test_account_provider_serving import _FakeClock

pytestmark = pytest.mark.integration


@pytest.fixture
async def owner_client(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[str, str, dict[str, str], _FakeClock, ProviderServingPool]:
    source_id = await _configure(async_client, monkeypatch)
    key_id, headers = await _key(async_client, "owner-life", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    clock = _FakeClock()
    pool = ProviderServingPool(SessionLocal, TokenEncryptor(), clock=clock)
    monkeypatch.setattr(grok_serving, "_pool", pool)
    monkeypatch.setattr(grok_session, "GROK_STATE_INDEX", GrokStateIndex(clock=clock, capacity=2))
    return source_id, key_id, headers, clock, pool


@pytest.mark.parametrize("failure", ["rate_limited", "free_usage_exhausted", "http_503"])
async def test_cooldown_expires_but_manual_pause_remains(
    async_client: AsyncClient,
    fake_relay: _FakeRelay,
    owner_client: tuple[str, str, dict[str, str], _FakeClock, ProviderServingPool],
    failure: str,
) -> None:
    source_id, _, headers, clock, pool = owner_client
    await _issue(async_client, fake_relay, headers)
    status = 503 if failure == "http_503" else 429
    fake_relay.error = grok.GrokUpstreamError(failure, "test failure", status)
    failed = await async_client.post(_V1, headers=headers, json=_replay(_BLOCK))
    assert failed.status_code == (502 if status == 503 else 429)
    fake_relay.error = None
    delay = pool.cooldown_remaining(GROK_PROVIDER, "first").total_seconds()
    assert delay > 1
    clock.advance(delay - 1)
    _assert_refused(await async_client.post(_V1, headers=headers, json=_replay(_BLOCK)), 503, "grok_owner_unavailable")
    plain = await async_client.post(_NATIVE, headers=headers, json=_request_body(_PUBLIC, stream=False))
    assert plain.status_code == 200 and "hi from grok" in plain.text
    clock.advance(1)
    recovered = await async_client.post(_NATIVE, headers=headers, json=_replay(_BLOCK, stream=True))
    assert recovered.status_code == 200 and "response.completed" in recovered.text
    assert [call.access_token == fake_relay.calls[0].access_token for call in fake_relay.calls] == [
        True,
        True,
        False,
        True,
    ]
    paused = await async_client.post("/api/provider-accounts/grok/first/state", json={"state": "paused"})
    assert paused.status_code == 200
    clock.advance(600)
    _assert_refused(await async_client.post(_V1, headers=headers, json=_replay(_BLOCK)), 503, "grok_owner_unavailable")
    assert fake_relay.started == 4 and get_source_bulkhead().in_flight(source_id) == 0


async def test_state_expires_while_egress_is_pending(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    owner_client: tuple[str, str, dict[str, str], _FakeClock, ProviderServingPool],
) -> None:
    source_id, key_id, headers, clock, pool = owner_client
    await _issue(async_client, fake_relay, headers)
    clock.advance(1799)
    hold = _RelayHold()

    async def delayed(*args: object, **kwargs: object) -> None:
        await hold.wait()

    with monkeypatch.context() as checks:
        checks.setattr(grok_serving, "resolve_upstream_route", delayed)
        async with asyncio.timeout(12), asyncio.TaskGroup() as group:
            request = group.create_task(async_client.post(_V1, headers=headers, json=_replay(_BLOCK)))
            await hold.entered.wait()
            clock.advance(1)
            hold.set()
    _assert_refused(request.result(), 503, "grok_account_changed")
    acquire = AsyncMock(wraps=pool.acquire)
    monkeypatch.setattr(pool, "acquire", acquire)
    _assert_refused(await async_client.post(_NATIVE, headers=headers, json=_replay(_BLOCK, stream=True)))
    acquire.assert_not_awaited()
    assert fake_relay.started == 1 and get_source_bulkhead().in_flight(source_id) == 0
    assert sorted(row.status for row in await _reservations(key_id)) == ["finalized", "released"]
    assert pool.cooldown_remaining(GROK_PROVIDER, "first").total_seconds() == 0


async def test_successful_replay_renews_a_binding_and_eviction_refuses_stale_state(
    async_client: AsyncClient,
    fake_relay: _FakeRelay,
    owner_client: tuple[str, str, dict[str, str], _FakeClock, ProviderServingPool],
) -> None:
    _, key_id, headers, clock, _ = owner_client
    await _issue(async_client, fake_relay, headers)
    await _issue(async_client, fake_relay, headers, "second-block")
    clock.advance(1790)
    assert (await async_client.post(_V1, headers=headers, json=_replay(_BLOCK))).status_code == 200
    await _issue(async_client, fake_relay, headers, "third-block")
    _assert_refused(await async_client.post(_V1, headers=headers, json=_replay("second-block")))
    clock.advance(11)
    recovered = await async_client.post(_NATIVE, headers=headers, json=_replay(_BLOCK))
    assert recovered.status_code == 200 and "hi from grok" in recovered.text
    assert fake_relay.calls[-1].access_token == fake_relay.calls[0].access_token
    assert [row.status for row in await _reservations(key_id)] == ["finalized"] * 5


async def test_cancel_after_reasoning_item_does_not_publish_ownership(
    async_client: AsyncClient,
    fake_relay: _FakeRelay,
    owner_client: tuple[str, str, dict[str, str], _FakeClock, ProviderServingPool],
) -> None:
    source_id, _, headers, _, _ = owner_client
    fake_relay.events = [grok.GrokStreamEvent(e["type"], e) for e in _events(item_only=True)[:-1]]
    hold = _RelayHold()
    fake_relay.hold_mid_stream = hold
    stream = _AsgiStream(
        app=_app(async_client), path=_V1, headers=headers, body=json.dumps(_request_body(_PUBLIC, stream=True)).encode()
    )
    try:
        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            group.create_task(stream.run())
            await hold.entered.wait()
            await stream.wait_for_text("response.output_item.done", timeout=5)
            stream.disconnect()
    finally:
        hold.set()
        fake_relay.hold_mid_stream = None
    assert fake_relay.started == fake_relay.finished == 1
    assert [r.status for r in await _source_rows(source_id)] == ["cancelled"]
    fake_relay.events = _success_events()
    _assert_refused(await async_client.post(_V1, headers=headers, json=_replay(_BLOCK)))
    assert fake_relay.started == 1 and get_source_bulkhead().in_flight(source_id) == 0
