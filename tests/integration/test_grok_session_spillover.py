"""A busy preferred Grok account may spill one turn without moving its session."""

from __future__ import annotations

import asyncio

import pytest
from httpx import AsyncClient

from app.modules.account_providers.serving import ProviderServingPool
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.test_grok_client_catalog import _PUBLIC, _configure, _key
from tests.integration.test_grok_json_failures import _RelayHold
from tests.integration.test_grok_subscription_responses import (
    _FakeRelay,
    _request_body,
    _reservations,
    _success_events,
)
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool

pytestmark = pytest.mark.integration
_V1 = "/v1/responses"
_NATIVE = "/backend-api/codex/responses"


async def test_grok_session_spillover_preserves_preferred_account(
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
        async_client, "session-spillover", assignedSourceIds=[source_id], weeklyTokenLimit=100000
    )
    headers["session_id"] = "grok-spillover-session"
    cache_key = "opaque-cache-session-fixture"
    fake_relay.events = _success_events()

    async def turn(path: str, *, stream: bool) -> None:
        response = await async_client.post(
            path, headers=headers, json=_request_body(_PUBLIC, stream=stream, prompt_cache_key=cache_key)
        )
        assert response.status_code == 200
        if stream:
            assert response.headers["content-type"].startswith("text/event-stream")
            completed = "response.completed" in response.text
            assert completed
        else:
            assert response.json()["status"] == "completed"
            assert response.json()["model"] == _PUBLIC

    hold = _RelayHold()
    async with asyncio.timeout(15):
        await turn(_V1, stream=False)
        fake_relay.hold_first_event = hold
        async with asyncio.TaskGroup() as group:
            held = group.create_task(turn(_NATIVE, stream=True))
            try:
                await hold.entered.wait()
                fake_relay.hold_first_event = None
                await turn(_V1, stream=False)
                assert fake_relay.started == 3 and fake_relay.finished == 2
                assert not held.done()
                assert get_source_bulkhead().in_flight(source_id) == 1
            finally:
                hold.set()
        await turn(_NATIVE, stream=True)
        # A fourth turn alone could return to the original account by LRU.
        # The fifth must still prefer it, even though it just served the fourth.
        await turn(_V1, stream=False)

    assert fake_relay.started == fake_relay.finished == 5
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert [r.status for r in await _reservations(key_id)] == ["finalized"] * 5
    preferred = [call.access_token == fake_relay.calls[0].access_token for call in fake_relay.calls]
    assert preferred == [True, True, False, True, True]
    wire_key = fake_relay.calls[0].payload.get("prompt_cache_key")
    assert isinstance(wire_key, str) and wire_key and wire_key not in (cache_key, headers["session_id"])
    assert all(call.payload.get("prompt_cache_key") == wire_key for call in fake_relay.calls)
    logs = await async_client.get("/api/request-logs", params={"apiKeyId": key_id})
    assert logs.status_code == 200
    rows = logs.json()["requests"]
    assert sorted(row["routeReason"] for row in rows) == ["preferred"] * 3 + ["preferred_busy", "rotation"]
    primary = {row["providerAccountRef"] for row in rows if row["routeReason"] != "preferred_busy"}
    (alternate,) = [row["providerAccountRef"] for row in rows if row["routeReason"] == "preferred_busy"]
    assert len(primary) == 1 and None not in primary and alternate and alternate not in primary
