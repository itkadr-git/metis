"""Stateless Grok history matching and publication through public Responses routes."""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from aiohttp import web
from httpx import AsyncClient

from app.core.clients import grok
from app.core.utils.sse import format_sse_event
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.api_keys.service import ApiKeysService
from app.modules.proxy.source_admission import get_source_bulkhead
from app.modules.proxy.thread_anchors import get_thread_anchor_index
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_grok_client_catalog import _OTHER, _PUBLIC, _configure, _key
from tests.integration.test_grok_explicit_sessions import _transport
from tests.integration.test_grok_json_failures import _RelayHold
from tests.integration.test_grok_subscription_responses import (
    _FakeRelay,
    _request_body,
    _reservations,
    _source_rows,
    _success_events,
)
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool

pytestmark = pytest.mark.integration
_V1 = "/v1/responses"
_NATIVE = "/backend-api/codex/responses/"
_INSTRUCTIONS = "shared-test-instructions-" + "x" * 520
_LOG = "app.modules.proxy.grok_session"
type History = list[dict[str, str]]


def _pair(marker: str) -> History:
    return [{"role": "assistant", "content": "reply-" + marker}, {"role": "user", "content": "question-" + marker}]


def _history(marker: str) -> History:
    return [
        {"role": "user", "content": "common-opening"},
        *_pair("shared"),
        *_pair(marker + "-1"),
        *_pair(marker + "-2"),
    ]


async def _setup(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str, dict[str, str]]:
    source_id = await _configure(client, monkeypatch)
    settings = await client.put(
        "/api/settings",
        json={"stickyThreadsEnabled": True, "preferEarlierResetAccounts": False, "apiKeyAuthEnabled": True},
    )
    assert settings.status_code == 200 and settings.json()["stickyThreadsEnabled"] is True
    key_id, headers = await _key(client, "transcripts", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    return source_id, key_id, headers


@pytest.mark.parametrize("bridge", [False, True], ids=["http", "bridge"])
async def test_history_reuses_verified_overlap_and_logs_a_private_reset(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    caplog: pytest.LogCaptureFixture,
    bridge: bool,
) -> None:
    source_id, key_id, headers = await _setup(async_client, monkeypatch)
    _transport(monkeypatch, sticky=True, bridge=bridge)
    caplog.set_level(logging.INFO, logger=_LOG)
    calls: list[tuple[int, str | None]] = []
    fixtures = {f"Bearer fixture-{name}": i for i, name in enumerate(("first", "second"))}
    codex = get_thread_anchor_index()
    before = len(codex), codex.index_size

    async def upstream(request: web.Request) -> web.Response:
        body = await request.json()
        assert request.path == "/v1/responses" and body["stream"] is True
        calls.append((fixtures[request.headers["Authorization"]], body.get("prompt_cache_key")))
        wire = "".join(format_sse_event(event.payload) for event in _success_events())
        return web.Response(text=wire, content_type="text/event-stream")

    original = _history("private-branch")
    appended = [*original, *_pair("added")]
    trimmed = [*appended[2:], *_pair("trimmed")]
    summary = [{"role": "user", "content": "common-opening"}, *_pair("private-summary"), *_pair("resumed")]
    async with stub_source_upstreams() as start, asyncio.timeout(25):
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", await start(upstream))
        for i, history in enumerate((original, appended, trimmed, trimmed, summary, [*summary, *_pair("after")])):
            result = await async_client.post(
                _V1 if i % 2 else _NATIVE,
                headers=headers,
                json=_request_body(_PUBLIC, input=history, instructions=_INSTRUCTIONS, stream=i in (0, 3, 5)),
            )
            assert result.status_code == 200 and "hi from grok" in result.text
            assert "prompt_cache_key" not in result.text
    assert len(calls) == 6 and all(cache for _, cache in calls)
    assert len(set(calls[:4])) == len(set(calls[4:])) == 1
    assert calls[0][1] != calls[4][1]
    logs = [record.getMessage() for record in caplog.records if record.name == _LOG]
    assert logs.count("grok_history outcome=anchor_reset") == 2
    for _, cache in calls:
        assert isinstance(cache, str) and str(UUID(cache)) == cache
        assert all(cache not in line for line in logs)
    assert not any(term in line for term in ("private-", key_id, _INSTRUCTIONS) for line in logs)
    assert (len(codex), codex.index_size) == before
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert [r.status for r in await _reservations(key_id)] == ["finalized"] * 6


async def _turn(
    client: AsyncClient,
    relay: _FakeRelay,
    headers: dict[str, str],
    history: History,
    *,
    model: str = _PUBLIC,
    instructions: str = _INSTRUCTIONS,
    stream: bool = False,
) -> str:
    response = await client.post(
        _NATIVE if stream else _V1,
        headers=headers,
        json=_request_body(model, input=history, instructions=instructions, stream=stream),
    )
    assert response.status_code == 200 and "hi from grok" in response.text
    value = relay.calls[-1].payload.get("prompt_cache_key")
    assert isinstance(value, str) and value
    return value


async def test_grok_history_never_merges_common_openings_scopes_or_explicit_signals(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
) -> None:
    source_id, key_id, first = await _setup(async_client, monkeypatch)
    _, second = await _key(async_client, "second", assignedSourceIds=[source_id])
    fake_relay.events = _success_events()
    a, b = _history("a"), _history("b")
    original = await _turn(async_client, fake_relay, first, a)
    branch = await _turn(async_client, fake_relay, first, b)
    tenant = await _turn(async_client, fake_relay, second, a)
    model = await _turn(async_client, fake_relay, first, a, model=_OTHER)
    instructions = await _turn(async_client, fake_relay, first, a, instructions=_INSTRUCTIONS + "changed")
    explicit = await _turn(async_client, fake_relay, {**first, "session_id": "forced-session"}, a)
    assert await _turn(async_client, fake_relay, first, [*a, *_pair("new-a")], stream=True) == original
    assert await _turn(async_client, fake_relay, first, [*b, *_pair("new-b")], stream=True) == branch
    updated = await async_client.patch(f"/api/api-keys/{key_id}", json={"allowedModels": [_PUBLIC]})
    assert updated.status_code == 200
    scope = await _turn(async_client, fake_relay, first, [*a, *_pair("new-a")])
    assert len({original, branch, tenant, model, instructions, explicit, scope}) == 7


async def test_ambiguous_grok_tail_must_mint_a_fresh_key(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
) -> None:
    _, _, headers = await _setup(async_client, monkeypatch)
    fake_relay.events = _success_events()
    tail = [*_pair("shared-tail-1"), *_pair("shared-tail-2")]
    a = await _turn(async_client, fake_relay, headers, [*_history("a"), *tail])
    b = await _turn(async_client, fake_relay, headers, [*_history("b"), *tail])
    ambiguous = await _turn(async_client, fake_relay, headers, [*tail, *_pair("new")])
    assert len({a, b, ambiguous}) == 3


async def test_late_grok_completion_cannot_replace_the_first_successful_branch(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
) -> None:
    source_id, _, headers = await _setup(async_client, monkeypatch)
    fake_relay.events = _success_events()
    root = _history("base")
    original = await _turn(async_client, fake_relay, headers, root)
    winning = [*root, *_pair("winner")]
    hold = _RelayHold()
    fake_relay.hold_first_event = hold
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        pending = group.create_task(
            async_client.post(
                _V1,
                headers=headers,
                json=_request_body(_PUBLIC, input=[*root, *_pair("late")], instructions=_INSTRUCTIONS, stream=False),
            )
        )
        try:
            await hold.entered.wait()
            fake_relay.hold_first_event = None
            assert await _turn(async_client, fake_relay, headers, winning, stream=True) == original
        finally:
            hold.set()
    assert pending.result().status_code == 200
    assert await _turn(async_client, fake_relay, headers, [*winning, *_pair("next")]) == original
    assert [r.status for r in await _source_rows(source_id)] == ["success"] * 4


async def test_grok_failed_key_settlement_does_not_publish_history(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
) -> None:
    _, key_id, headers = await _setup(async_client, monkeypatch)
    fake_relay.events = _success_events()
    root = _history("base")
    original = await _turn(async_client, fake_relay, headers, root)
    with monkeypatch.context() as checks:
        checks.setattr(ApiKeysService, "finalize_usage_reservation", AsyncMock(side_effect=RuntimeError("fixture")))
        response = await async_client.post(
            _V1,
            headers=headers,
            json=_request_body(_PUBLIC, input=[*root, *_pair("failed")], instructions=_INSTRUCTIONS, stream=False),
        )
    assert response.status_code == 502 and response.json()["error"]["code"] == "usage_settlement_failed"
    assert await _turn(async_client, fake_relay, headers, [*root, *_pair("replacement")]) == original
    assert sorted(r.status for r in await _reservations(key_id)) == ["finalized", "finalized", "released"]
