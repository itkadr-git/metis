"""Owner-sensitive Grok continuations with two independently schedulable accounts."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from httpx import AsyncClient, Response

from app.core.clients import grok
from app.core.utils.sse import format_sse_event
from app.modules.account_providers.descriptors import GROK_PROVIDER
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.api_keys.service import ApiKeysService
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_grok_client_catalog import _OTHER, _PUBLIC, _configure, _key, _onboard
from tests.integration.test_grok_explicit_sessions import _transport
from tests.integration.test_grok_function_history import _events_for_turn, _message, _read_turn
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
_BLOCK = "opaque-reasoning-fixture"
_CODE = "model_source_continuity_unsupported"


def _reasoning(block: str = _BLOCK) -> dict[str, Any]:
    return {"type": "reasoning", "summary": [{"type": "summary_text", "text": "summary"}], "encrypted_content": block}


def _replay(*blocks: str, stream: bool = False, model: str = _PUBLIC) -> dict[str, Any]:
    return _request_body(
        model,
        stream=stream,
        input=[
            {"role": "user", "content": "remember"},
            *(_reasoning(block) for block in blocks),
            _message("ok"),
            {"role": "user", "content": "continue"},
        ],
    )


def _events(block: str = _BLOCK, *, item_only: bool = False) -> list[dict[str, Any]]:
    reasoning = {**_reasoning(block), "id": "rs_local", "status": "completed"}
    events = _events_for_turn("resp_state", [_message("ok")] if item_only else [reasoning, _message("ok")], "full")
    if item_only:
        events.insert(1, {"type": "response.output_item.done", "output_index": 0, "item": reasoning})
    return [{**event, "sequence_number": i} for i, event in enumerate(events)]


async def _issue(client: AsyncClient, relay: _FakeRelay, headers: dict[str, str], block: str = _BLOCK) -> None:
    relay.events = [grok.GrokStreamEvent(e["type"], e) for e in _events(block)]
    response = await client.post(_V1, headers=headers, json=_request_body(_PUBLIC, stream=False))
    assert response.status_code == 200 and response.json()["output"][0]["encrypted_content"] == block
    relay.events = _success_events()


def _assert_refused(response: Response, status: int = 400, code: str = _CODE) -> None:
    assert response.status_code == status and response.json()["error"]["code"] == code
    assert _BLOCK not in response.text and "fixture-first" not in response.text


@pytest.mark.parametrize("stream", [False, True], ids=["json-first", "sse-first"])
async def test_real_wire_replay_requires_issuer_when_soft_affinity_is_disabled(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, grok_pool: ProviderServingPool, stream: bool
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _transport(monkeypatch, sticky=False, bridge=stream)
    key_id, headers = await _key(async_client, "issuer", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    accounts: list[int] = []
    fixture_ids = {f"Bearer fixture-{name}": i for i, name in enumerate(("first", "second"))}

    async def upstream(request: web.Request) -> web.Response:
        body = await request.json()
        accounts.append(fixture_ids[request.headers["Authorization"]])
        if len(accounts) == 2:
            assert body["input"][1] == _reasoning()
        events = (
            _events(item_only=stream)
            if len(accounts) == 1
            else _events_for_turn(f"resp_next_{len(accounts)}", [_message("delivered")], "full")
        )
        return web.Response(text="".join(format_sse_event(e) for e in events), content_type="text/event-stream")

    async with stub_source_upstreams() as start, asyncio.timeout(15):
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", await start(upstream))
        first = await async_client.post(
            _NATIVE if stream else _V1,
            headers=headers,
            json=_request_body(_PUBLIC, stream=stream, include=["reasoning.encrypted_content"]),
        )
        result, events = _read_turn(first, stream=stream)
        state = (
            next(e["item"] for e in events if e["type"] == "response.output_item.done")
            if stream
            else result["output"][0]
        )
        second = await async_client.post(
            _V1 if stream else _NATIVE, headers=headers, json=_replay(state["encrypted_content"], stream=not stream)
        )
        delivered, _ = _read_turn(second, stream=not stream)
        assert delivered["output"][0]["content"][0]["text"] == "delivered"
        neutral = await async_client.post(_V1, headers=headers, json=_request_body(_PUBLIC, stream=False))
        assert neutral.status_code == 200
    assert accounts == [0, 0, 1]
    assert [r.status for r in await _reservations(key_id)] == ["finalized"] * 3
    rows = {r.request_id: r for r in await _source_rows(source_id)}
    assert rows["resp_next_2"].route_reason == "owner"
    assert rows["resp_next_2"].provider_account_ref == rows["resp_state"].provider_account_ref
    assert rows["resp_next_3"].provider_account_ref != rows["resp_state"].provider_account_ref


@pytest.mark.parametrize("case", ["unknown", "other-key", "model", "scope", "mixed", "disputed", "foreign-session"])
async def test_unverified_state_never_reaches_selection(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
    case: str,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key_id, headers = await _key(async_client, "first", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    blocks = [_BLOCK]
    if case != "unknown":
        await _issue(async_client, fake_relay, headers)
    if case == "other-key":
        key_id, headers = await _key(async_client, "other", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    elif case == "scope":
        assert (
            await async_client.patch(f"/api/api-keys/{key_id}", json={"allowedModels": [_PUBLIC]})
        ).status_code == 200
    elif case in ("mixed", "disputed"):
        if case == "mixed":
            blocks.append("other-state")
        await _issue(async_client, fake_relay, headers, blocks[-1])
        assert fake_relay.calls[0].access_token != fake_relay.calls[1].access_token
    elif case == "foreign-session":
        headers = {**headers, "thread-id": "foreign"}
    before = len(await _reservations(key_id))
    acquire = AsyncMock(wraps=grok_pool.acquire)
    monkeypatch.setattr(grok_pool, "acquire", acquire)
    fake_relay.events = _success_events()
    count = fake_relay.started
    for path in (_V1, _NATIVE):
        result = await async_client.post(
            path,
            headers=headers,
            json=_replay(*blocks, model=_OTHER if case == "model" else _PUBLIC, stream=path == _NATIVE),
        )
        _assert_refused(result)
    acquire.assert_not_awaited()
    assert fake_relay.started == count and len(await _reservations(key_id)) == before
    assert get_source_bulkhead().in_flight(source_id) == 0


async def test_busy_owner_refuses_spillover_and_still_accepts_plain_turns_elsewhere(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key_id, headers = await _key(async_client, "busy", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    await _issue(async_client, fake_relay, headers)
    hold = _RelayHold()
    fake_relay.hold_first_event = hold
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        held = group.create_task(async_client.post(_V1, headers=headers, json=_replay(_BLOCK)))
        try:
            await hold.entered.wait()
            fake_relay.hold_first_event = None
            busy = await async_client.post(_NATIVE, headers=headers, json=_replay(_BLOCK, stream=True))
            _assert_refused(busy, 503, "model_source_busy")
            assert busy.headers["retry-after"] == "1" and fake_relay.started == 2
            neutral = await async_client.post(_V1, headers=headers, json=_request_body(_PUBLIC, stream=False))
            assert neutral.status_code == 200 and not held.done()
        finally:
            hold.set()
    assert held.result().status_code == 200
    recovered = await async_client.post(_V1, headers=headers, json=_replay(_BLOCK))
    assert recovered.status_code == 200
    assert [call.access_token == fake_relay.calls[0].access_token for call in fake_relay.calls] == [
        True,
        True,
        False,
        True,
    ]
    assert sorted(row.status for row in await _reservations(key_id)) == ["finalized"] * 4 + ["released"]
    assert get_source_bulkhead().in_flight(source_id) == 0


@pytest.mark.parametrize(
    "change", ["pause", "replace", "model", "invalid_credentials", "rate_limited", "free_usage_exhausted", "http_503"]
)
async def test_unavailable_owner_never_decrypts_another_grant(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
    change: str,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key_id, headers = await _key(async_client, "limited", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    await _issue(async_client, fake_relay, headers)
    if change == "pause":
        paused = await async_client.post("/api/provider-accounts/grok/first/state", json={"state": "paused"})
        assert paused.status_code == 200
    elif change == "replace":
        assert await _onboard(async_client, "first") == source_id
    elif change == "model":
        monkeypatch.setattr(
            grok, "list_grok_models", AsyncMock(return_value=[grok.GrokModelInfo("secondary", "Other")])
        )
        assert (
            await async_client.post("/api/provider-accounts/grok/auth/sync", json={"accountKey": "first"})
        ).status_code == 200
    else:
        status = {"invalid_credentials": 401, "http_503": 503}.get(change, 429)
        fake_relay.error = grok.GrokUpstreamError(change, "test failure", status)
        upstream_error = await async_client.post(_V1, headers=headers, json=_replay(_BLOCK))
        assert upstream_error.status_code == (429 if status == 429 else 502)
        assert fake_relay.calls[0].access_token == fake_relay.calls[-1].access_token
        fake_relay.error = None
    before = fake_relay.started
    with monkeypatch.context() as checks:
        decrypt = Mock(wraps=ProviderAccountRepository.decrypt_credentials)
        checks.setattr(ProviderAccountRepository, "decrypt_credentials", decrypt)
        refused = await async_client.post(_NATIVE, headers=headers, json=_replay(_BLOCK, stream=True))
        _assert_refused(refused, 503, "grok_owner_unavailable")
        decrypt.assert_not_called()
    assert fake_relay.started == before and get_source_bulkhead().in_flight(source_id) == 0
    assert any(r.status == "released" for r in await _reservations(key_id))
    assert any(
        r.error_code == "grok_owner_unavailable" and r.upstream_status_code is None
        for r in await _source_rows(source_id)
    )
    free = await async_client.post(_V1, headers=headers, json=_request_body(_PUBLIC, stream=False))
    assert free.status_code == 200 and fake_relay.calls[-1].access_token != fake_relay.calls[0].access_token
    assert grok_pool.cooldown_remaining(GROK_PROVIDER, "second").total_seconds() == 0


async def test_failed_json_settlement_cannot_publish_opaque_state(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key_id, headers = await _key(async_client, "unsettled", assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    fake_relay.events = [grok.GrokStreamEvent(e["type"], e) for e in _events()]
    with monkeypatch.context() as checks:
        checks.setattr(ApiKeysService, "finalize_usage_reservation", AsyncMock(side_effect=RuntimeError("fixture")))
        failed = await async_client.post(_V1, headers=headers, json=_request_body(_PUBLIC, stream=False))
    assert failed.status_code == 502 and failed.json()["error"]["code"] == "usage_settlement_failed"
    _assert_refused(await async_client.post(_V1, headers=headers, json=_replay(_BLOCK)))
    assert [r.status for r in await _reservations(key_id)] == ["released"] and fake_relay.started == 1
