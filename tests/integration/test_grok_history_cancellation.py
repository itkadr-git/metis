"""Exercise implicit Grok history affinity after a public HTTP disconnect."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import Mock

import pytest
from httpx import AsyncClient

from app.modules.account_providers.serving import ProviderServingPool
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.test_grok_client_catalog import _PUBLIC, _configure, _key
from tests.integration.test_grok_json_failures import _AsgiStream, _RelayHold
from tests.integration.test_grok_subscription_responses import (
    _app,
    _drain,
    _FakeRelay,
    _request_body,
    _reservations,
    _success_events,
)
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_ROUTE = "/v1/responses"


async def test_grok_disconnect_does_not_move_implicit_history_affinity(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    settings = await async_client.put(
        "/api/settings",
        json={"stickyThreadsEnabled": True, "preferEarlierResetAccounts": False, "apiKeyAuthEnabled": True},
    )
    assert settings.status_code == 200 and settings.json()["stickyThreadsEnabled"] is True
    key_id, headers = await _key(
        async_client, "history-cancellation", assignedSourceIds=[source_id], weeklyTokenLimit=1000000
    )
    release = Mock(wraps=grok_pool.release)
    monkeypatch.setattr(grok_pool, "release", release)

    history = [
        {"role": "user", "content": "Plan a short walk through the botanical garden."},
        {"role": "assistant", "content": "Start at the rose beds near the south entrance."},
        {"role": "user", "content": "Where should I stop to sketch?"},
        {"role": "assistant", "content": "Try the shaded bench by the lily pond."},
        {"role": "user", "content": "Which path is easiest after the pond?"},
        {"role": "assistant", "content": "Follow the paved path beside the fern collection."},
        {"role": "user", "content": "Where should the walk end?"},
    ]
    fake_relay.events = _success_events()
    first = await async_client.post(_ROUTE, headers=headers, json=_request_body(_PUBLIC, input=history, stream=False))
    assert first.status_code == 200
    assert first.json()["status"] == "completed"
    answer = first.json()["output"][0]["content"][0]["text"]
    assert isinstance(answer, str) and answer
    prefix = [*history, {"role": "assistant", "content": answer}]
    abandoned = [*prefix, {"role": "user", "content": "Add a detour to the herb garden."}]
    alternate = [*prefix, {"role": "user", "content": "Find a sheltered spot to wait for the rain to pass."}]
    success_events = fake_relay.events
    fake_relay.events = success_events[:1]
    hold = _RelayHold()
    fake_relay.hold_mid_stream = hold
    stream = _AsgiStream(
        app=_app(async_client),
        path=_ROUTE,
        headers=headers,
        body=json.dumps(_request_body(_PUBLIC, input=abandoned, stream=False)).encode(),
    )
    try:
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            group.create_task(stream.run())
            await asyncio.wait_for(hold.entered.wait(), timeout=5)
            if stream.status is not None:
                pytest.fail("The held relay had already received a downstream status", pytrace=False)
            assert (fake_relay.started, fake_relay.finished) == (2, 1)
            assert get_source_bulkhead().in_flight(source_id) == 1
            stream.disconnect()
    finally:
        fake_relay.hold_mid_stream = None
        hold.set()
    fake_relay.events = success_events

    await _drain(async_client)
    assert (fake_relay.finished, release.call_count) == (2, 1)
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert sorted(row.status for row in await _reservations(key_id)) == ["finalized", "released"]

    last = await async_client.post(_ROUTE, headers=headers, json=_request_body(_PUBLIC, input=alternate, stream=False))
    assert last.status_code == 200
    assert last.json().get("status") == "completed"
    assert (len(fake_relay.calls), fake_relay.finished, release.call_count) == (3, 3, 1)
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert sorted(row.status for row in await _reservations(key_id)) == ["finalized", "finalized", "released"]

    cache_keys = [call.payload.get("prompt_cache_key") for call in fake_relay.calls]
    if not all(isinstance(cache_key, str) and cache_key for cache_key in cache_keys):
        pytest.fail("All three relay attempts must carry a nonempty prompt_cache_key", pytrace=False)
    if len(set(cache_keys)) != 1:
        pytest.fail("The cancelled continuation must preserve the successful history's prompt_cache_key", pytrace=False)
