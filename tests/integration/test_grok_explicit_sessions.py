"""Exercise Grok locality and provider cache isolation through both HTTP formats."""

from __future__ import annotations

import asyncio
import json
from random import Random
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from aiohttp import web
from httpx import AsyncClient

from app.core.clients import grok
from app.core.utils.sse import format_sse_event
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_grok_client_catalog import _OTHER, _PUBLIC, _configure, _key, _mapping, _onboard
from tests.integration.test_grok_subscription_responses import (
    PUBLIC_MODEL,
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
from tests.integration.test_http_responses_bridge import (
    _install_proxy_settings,
    _make_app_settings,
    _make_dashboard_settings,
)

pytestmark = pytest.mark.integration
_V1 = "/v1/responses"
_NATIVE = "/backend-api/codex/responses/"
_CLIENT_SEED = "private-cache-seed-fixture"


def _transport(monkeypatch: pytest.MonkeyPatch, *, sticky: bool, bridge: bool) -> None:
    settings = _make_dashboard_settings()
    settings.api_key_auth_enabled = True
    settings.sticky_threads_enabled = sticky
    settings.upstream_stream_transport = "auto" if bridge else "http"
    settings.http_downstream_transport_policy = "always_websocket" if bridge else "always_http"
    _install_proxy_settings(monkeypatch, app_settings=_make_app_settings(enabled=True), dashboard_settings=settings)


@pytest.mark.parametrize("count", [1, 2, 3, 4])
@pytest.mark.parametrize("shuffled", [False, True], ids=["ordered", "shuffled"])
async def test_grok_explicit_sessions_keep_all_continuations_on_one_account(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    count: int,
    shuffled: bool,
) -> None:
    settings = await async_client.put(
        "/api/settings",
        json={"stickyThreadsEnabled": True, "preferEarlierResetAccounts": False, "apiKeyAuthEnabled": True},
    )
    assert settings.status_code == 200 and settings.json()["stickyThreadsEnabled"] is True
    _transport(monkeypatch, sticky=True, bridge=shuffled)
    monkeypatch.setattr(grok, "list_grok_models", AsyncMock(return_value=[grok.GrokModelInfo("alpha", "Alpha")]))
    names = ("first", "second", "third")
    source_id = await _onboard(async_client, names[0])
    for name in names[1:]:
        assert await _onboard(async_client, name) == source_id
    key_id, headers = await _key(async_client, "interleaved", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    seen: list[tuple[int, str | None]] = []
    fixture_ids = {f"Bearer fixture-{name}": i for i, name in enumerate(names)}

    async def upstream(request: web.Request) -> web.Response:
        body = await request.json()
        assert request.path == "/v1/responses" and body["stream"] is True and body["model"] == "alpha"
        assert not {"session_id", "thread-id", "x-grok-conv-id"}.intersection(k.lower() for k in request.headers)
        seen.append((fixture_ids[request.headers["Authorization"]], body.get("prompt_cache_key")))
        events = _success_events()
        for event in events:
            if isinstance(response := event.payload.get("response"), dict):
                response["id"] = f"resp_turn_{len(seen)}"
                response["prompt_cache_key"] = body.get("prompt_cache_key")
        return web.Response(text="".join(format_sse_event(e.payload) for e in events), content_type="text/event-stream")

    random = Random(2712)
    turns: list[list[tuple[int, str | None]]] = [[] for _ in range(count)]
    async with stub_source_upstreams() as start, asyncio.timeout(90):
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", await start(upstream))
        for step in range(12):
            order = list(range(count))
            if shuffled:
                random.shuffle(order)
            for i in order:
                conversation = f"private-session-{i}"
                path = _NATIVE if step % 2 else _V1
                streaming = (i + step // 2) % 2 == 0
                response = await async_client.post(
                    path,
                    headers={**headers, "session_id": "shared-process", "thread-id": conversation},
                    json=_request_body(
                        "grok/alpha",
                        instructions="Shared instructions",
                        stream=streaming,
                        input=[{"role": "user", "content": f"task {i} step {j}"} for j in range(step + 1)],
                    ),
                )
                assert response.status_code == 200 and "hi from grok" in response.text
                assert len(seen) == sum(map(len, turns)) + 1
                turns[i].append(seen[-1])
                assert conversation not in response.text
                if seen[-1][1]:
                    assert "prompt_cache_key" not in response.text
    assert [len({account for account, _ in history}) for history in turns] == [1] * count
    assert len({history[0][0] for history in turns}) == min(count, 3)
    assert all(len(set(history)) == 1 for history in turns)
    assert len({history[0][1] for history in turns}) == count
    for history in turns:
        cache = history[0][1]
        assert isinstance(cache, str) and str(UUID(cache)) == cache
    assert [r.status for r in await _reservations(key_id)] == ["finalized"] * (12 * count)
    assert get_source_bulkhead().in_flight(source_id) == 0
    rows = await _source_rows(source_id)
    assert len(rows) == 12 * count and all(row.status == "success" for row in rows)


async def test_grok_cache_namespace_tracks_client_mapping_and_access(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    first_id, first = await _key(async_client, "client-one", assignedSourceIds=[source_id])
    _, second = await _key(async_client, "client-two", assignedSourceIds=[source_id])
    fake_relay.events = _success_events()

    async def submit(headers: dict[str, str], model: str, *, camel: bool = False) -> str:
        field = "promptCacheKey" if camel else "prompt_cache_key"
        response = await async_client.post(
            _V1 if camel else _NATIVE, headers=headers, json=_request_body(model, stream=camel, **{field: _CLIENT_SEED})
        )
        assert response.status_code == 200 and "hi from grok" in response.text
        body = fake_relay.calls[-1].payload
        assert "promptCacheKey" not in body
        cache = body.get("prompt_cache_key")
        assert isinstance(cache, str) and cache and cache != _CLIENT_SEED and first_id not in cache
        return cache

    original = await submit(first, _PUBLIC)
    assert await submit(first, _PUBLIC, camel=True) == original
    other_key = await submit(second, _PUBLIC)
    other_model = await submit(first, _OTHER)
    changed = await async_client.patch(f"/api/api-keys/{first_id}", json={"allowedModels": [_PUBLIC, _OTHER]})
    assert changed.status_code == 200
    new_scope = await submit(first, _PUBLIC)
    reordered = await async_client.patch(f"/api/api-keys/{first_id}", json={"allowedModels": [_OTHER, _PUBLIC]})
    assert reordered.status_code == 200 and await submit(first, _PUBLIC) == new_scope
    override = {"prompt_cache_key": "operator-seed", "promptCacheKey": "operator-alias"}
    mapped = _mapping(rawMetadataJson=json.dumps({"upstream_model": "secondary", "source_request_overrides": override}))
    updated = await async_client.patch(f"/api/model-sources/{source_id}", json={"models": [mapped]})
    assert updated.status_code == 200
    remapped = await submit(first, _PUBLIC)
    assert fake_relay.calls[-1].payload["model"] == "secondary"
    assert len({original, other_key, other_model, new_scope, remapped}) == 5
    response = await async_client.post(_V1, headers=first, json=_request_body(_PUBLIC, stream=False))
    assert response.status_code == 200
    assert not {"prompt_cache_key", "promptCacheKey"}.intersection(fake_relay.calls[-1].payload)


async def test_grok_disabled_stickiness_keeps_cache_private_and_continuity_guarded(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _transport(monkeypatch, sticky=False, bridge=True)
    settings = await async_client.put(
        "/api/settings",
        json={"stickyThreadsEnabled": False, "preferEarlierResetAccounts": False, "apiKeyAuthEnabled": True},
    )
    assert settings.status_code == 200 and settings.json()["stickyThreadsEnabled"] is False
    _, headers = await _key(async_client, "disabled", assignedSourceIds=[source_id])
    fake_relay.events = _success_events()
    for path, header in ((_V1, "session-id"), (_NATIVE, "x-codex-session-id")):
        request_headers = {**headers, header: _CLIENT_SEED}
        result = await async_client.post(path, headers=request_headers, json=_request_body(_PUBLIC, stream=path == _V1))
        assert result.status_code == 200
        blocked = await async_client.post(
            path, headers=request_headers, json=_request_body(_PUBLIC, previous_response_id="resp_foreign")
        )
        assert blocked.status_code == 400 and blocked.json()["error"]["code"] == "model_source_continuity_unsupported"
    first, second = fake_relay.calls
    assert first.access_token != second.access_token
    cache = first.payload.get("prompt_cache_key")
    assert isinstance(cache, str) and cache != _CLIENT_SEED and cache == second.payload.get("prompt_cache_key")


async def test_grok_anonymous_requests_drop_cache_seeds(
    async_client: AsyncClient,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
) -> None:
    await _seed_grok_account()
    await _create_grok_source(async_client)
    fake_relay.events = _success_events()
    for path in (_V1, _NATIVE):
        response = await async_client.post(
            path,
            headers={"session_id": "public-guest"},
            json=_request_body(PUBLIC_MODEL, prompt_cache_key=_CLIENT_SEED, stream=path == _NATIVE),
        )
        assert response.status_code == 200
        assert "prompt_cache_key" not in fake_relay.calls[-1].payload


async def test_grok_distinguishes_explicit_sources_and_discards_provider_echoes(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _, headers = await _key(async_client, "signals", assignedSourceIds=[source_id])
    for event in _success_events():
        payload = dict(event.payload)
        payload["promptCacheKey"] = "provider-private-echo"
        if isinstance(response := payload.get("response"), dict):
            payload["response"] = {**response, "prompt_cache_key": "provider-private-echo"}
        fake_relay.events.append(grok.GrokStreamEvent(event.event_type, payload))
    values: list[str] = []
    for index, extra in enumerate(
        (
            {},
            {"session_id": "a"},
            {"thread-id": "b"},
            {"session_id": "a", "thread-id": "b"},
            {"session_id": "b", "thread-id": "a"},
        )
    ):
        result = await async_client.post(
            _NATIVE if index % 2 else _V1,
            headers={**headers, "X-Grok-Conv-Id": "xai-conversation", **extra},
            json=_request_body(_PUBLIC, stream=bool(index % 2)),
        )
        assert result.status_code == 200 and "provider-private-echo" not in result.text
        cache = fake_relay.calls[-1].payload.get("prompt_cache_key")
        assert isinstance(cache, str) and cache
        values.append(cache)
    assert len(set(values)) == len(values)
    for task in ("one", "two"):
        response = await async_client.post(
            _V1, headers=headers, json=_request_body(_PUBLIC, instructions="same", input=task)
        )
        assert response.status_code == 200 and "prompt_cache_key" not in fake_relay.calls[-1].payload
