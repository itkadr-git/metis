"""Grok tool restrictions and effective schema observations on public Responses."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from httpx import AsyncClient

from app.core.clients import grok
from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.api_keys.service import ApiKeysService
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import _AsgiStream, stub_source_upstreams
from tests.integration.test_grok_client_catalog import _PRIVATE, _PUBLIC, _configure, _key, _mapping
from tests.integration.test_grok_explicit_sessions import _transport
from tests.integration.test_grok_function_history import _calls, _events_for_turn, _message, _read_turn
from tests.integration.test_grok_json_failures import _RelayHold
from tests.integration.test_grok_subscription_responses import (
    _app,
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
_LOG = "app.modules.model_sources.grok_tools"
_FUNCTION = "private_fixture_function"
_INSTRUCTIONS = "private fixture instructions"
_SEED = "private-fixture-thread"
_SEARCH = {"type": "web_search_preview"}


def _tool(kind: str = "string", *, reverse: bool = False) -> dict[str, Any]:
    details = {"type": kind, "description": "private parameter detail"}
    return {
        "type": "function",
        "name": _FUNCTION,
        "parameters": {"type": "object", "properties": {"x": dict(reversed(details.items())) if reverse else details}},
    }


def _events(index: int, cached: int | None) -> list[dict[str, Any]]:
    events = _events_for_turn(f"resp_tools_{index}", [_message("ack")], "full")
    usage: dict[str, Any] = {"input_tokens": 1000, "output_tokens": 5}
    if cached is not None:
        usage["input_tokens_details"] = {"cached_tokens": cached}
    events[-1]["response"]["usage"] = usage
    return events


def _observations(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == _LOG and record.getMessage().startswith("grok_tools ")
    ]


@pytest.mark.parametrize("bridge", [True, False], ids=["bridge", "http"])
async def test_none_survives_search_filter_and_capability_changes_on_wire(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    bridge: bool,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _transport(monkeypatch, sticky=True, bridge=bridge)
    key_id, headers = await _key(async_client, "denied-tools", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    seen: list[dict[str, Any]] = []

    async def upstream(request: web.Request) -> web.Response:
        seen.append(await request.json())
        return web.Response(
            text="".join(format_sse_event(e) for e in _events(len(seen), 0)), content_type="text/event-stream"
        )

    async with stub_source_upstreams() as start, asyncio.timeout(30):
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", await start(upstream))
        for supported in (False, True):
            metadata = {
                "upstream_model": _PRIVATE,
                "supports_search_tool": supported,
                "source_request_overrides": {"tools": [{"type": "x_search"}], "tool_choice": "auto"},
            }
            updated = await async_client.patch(
                f"/api/model-sources/{source_id}", json={"models": [_mapping(rawMetadataJson=json.dumps(metadata))]}
            )
            assert updated.status_code == 200
            for i, tools in enumerate(([_SEARCH], [_SEARCH, _tool()], [], [_tool()])):
                streaming = i % 2 == 0
                response = await async_client.post(
                    _V1 if streaming == bridge else _NATIVE,
                    headers=headers,
                    json=_request_body(
                        _PUBLIC,
                        stream=streaming,
                        tools=tools,
                        tool_choice="none",
                        parallel_tool_calls=True,
                        include=["web_search_call.action.sources", "reasoning.encrypted_content"]
                        if _SEARCH in tools
                        else [],
                    ),
                )
                result, _ = _read_turn(response, stream=streaming)
                assert result["output"] == [_message("ack")]
    assert len(seen) == 8
    assert [body.get("tool_choice") for body in seen] == ["none"] * 8
    assert "tools" not in seen[0] and "parallel_tool_calls" not in seen[0]
    assert seen[0]["include"] == ["reasoning.encrypted_content"]
    assert seen[1]["tools"] == [_tool()]
    assert seen[4]["tools"] == [{"type": "web_search"}]
    assert seen[5]["tools"] == [{"type": "web_search"}, _tool()]
    assert seen[2]["tools"] == seen[6]["tools"] == []
    assert seen[3]["tools"] == seen[7]["tools"] == [_tool()]
    assert [r.status for r in await _reservations(key_id)] == ["finalized"] * 8


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("violation", ["function", "search", "arguments", "terminal", "hosted-event"])
async def test_disabled_provider_calls_never_reach_the_client(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
    stream: bool,
    violation: str,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key_id, headers = await _key(async_client, "none", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    frames = _events(1, 150)
    item = _calls("forbidden-content")[0]
    if violation == "terminal":
        frames[-1]["response"]["output"] = [item]
    elif violation == "arguments":
        frames.insert(
            1, {"type": "response.function_call_arguments.delta", "delta": "forbidden-content", "output_index": 0}
        )
    elif violation == "hosted-event":
        frames.insert(
            1, {"type": "response.web_search_call.in_progress", "item_id": "forbidden-content", "output_index": 0}
        )
    else:
        if violation == "search":
            item = {"type": "web_search_call", "id": "forbidden-content", "status": "completed"}
        frames.insert(1, {"type": "response.output_item.added", "output_index": 0, "item": item})
    fake_relay.events = [grok.GrokStreamEvent(e["type"], e) for e in frames]
    response = await async_client.post(
        _NATIVE if stream else _V1,
        headers=headers,
        json=_request_body(_PUBLIC, stream=stream, tools=[_tool()], tool_choice="none"),
    )
    assert response.status_code == (200 if stream else 502)
    assert all(
        value not in response.text
        for value in ("forbidden-content", "echo_marker", "function_call", "web_search_call", "response.completed")
    )
    if stream:
        events = [event for block in response.text.split("\n\n") if (event := parse_sse_data_json(block))]
        assert [e["type"] for e in events if e["type"] in grok.GROK_TERMINAL_EVENT_TYPES] == ["response.failed"]
    else:
        assert response.json()["error"]["code"] == "model_source_response_failed"
    assert fake_relay.started == fake_relay.finished == 1
    assert [r.status for r in await _reservations(key_id)] == ["released"]
    assert [r.status for r in await _source_rows(source_id)] == ["error"]
    assert get_source_bulkhead().in_flight(source_id) == 0


async def test_schema_control_series_preserve_cache_identity_and_report_only_counts(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key_id, headers = await _key(async_client, "schema", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    caplog.set_level(logging.INFO, logger=_LOG)
    seen: list[dict[str, Any]] = []
    counts = [None, 800, 700, 0, 900]
    tools = [_tool(), _tool(), _tool(reverse=True), _tool("integer"), _tool("integer")]

    async def upstream(request: web.Request) -> web.Response:
        index = len(seen)
        seen.append(await request.json())
        return web.Response(
            text="".join(format_sse_event(e) for e in _events(index, counts[index])), content_type="text/event-stream"
        )

    async with stub_source_upstreams() as start, asyncio.timeout(25):
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", await start(upstream))
        for index, tool in enumerate(tools):
            stream = bool(index % 2)
            result = await async_client.post(
                _V1 if stream else _NATIVE,
                headers={**headers, "thread-id": _SEED},
                json=_request_body(
                    _PUBLIC, stream=stream, tools=[tool], tool_choice="none", instructions=_INSTRUCTIONS
                ),
            )
            returned, _ = _read_turn(result, stream=stream)
            assert returned["usage"].get("input_tokens_details", {}).get("cached_tokens") == counts[index]
    assert len(seen) == 5 and len({body["prompt_cache_key"] for body in seen}) == 1
    assert [json.dumps(body["tools"][0]) for body in seen] == [json.dumps(tool) for tool in tools]
    logs = _observations(caplog)
    expected = ["first", "unchanged", "reordered", "changed", "unchanged"]
    assert len(logs) == len(expected)
    for line, label, count in zip(logs, expected, counts, strict=True):
        assert f"schema={label}" in line
        assert f"cached_tokens={count if count is not None else 'unknown'}" in line and "input_tokens=1000" in line
        assert all(
            marker not in line
            for marker in (key_id, _SEED, _FUNCTION, _INSTRUCTIONS, "private parameter", seen[0]["prompt_cache_key"])
        )
    assert [r.status for r in await _reservations(key_id)] == ["finalized"] * 5


async def test_failed_comparison_does_not_replace_successful_baseline_or_cross_tenants(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    caplog: pytest.LogCaptureFixture,
    fake_relay: _FakeRelay,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _, first = await _key(async_client, "first", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    _, other = await _key(async_client, "second", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    fake_relay.events = _success_events()
    caplog.set_level(logging.INFO, logger=_LOG)

    async def submit(headers: dict[str, str], tool: dict[str, Any]) -> int:
        response = await async_client.post(
            _V1, headers={**headers, "session_id": _SEED}, json=_request_body(_PUBLIC, stream=False, tools=[tool])
        )
        return response.status_code

    assert await submit(first, _tool()) == 200
    with monkeypatch.context() as checks:
        checks.setattr(ApiKeysService, "finalize_usage_reservation", AsyncMock(side_effect=RuntimeError("fixture")))
        assert await submit(first, _tool("number")) == 502
    assert await submit(other, _tool("integer")) == 200
    assert await submit(first, _tool()) == 200
    assert [line.split()[1] for line in _observations(caplog)] == ["schema=first", "schema=first", "schema=unchanged"]


async def test_partial_allowed_tools_keep_only_declared_exact_matches(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    fake_relay: _FakeRelay,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _, headers = await _key(async_client, "partial", assignedSourceIds=[source_id])
    fake_relay.events = _success_events()
    permitted = {"type": "function", "name": _FUNCTION}
    choice = {
        "type": "allowed_tools",
        "mode": "required",
        "tools": [_SEARCH, permitted, {"type": "function", "name": "unrelated"}],
    }
    response = await async_client.post(
        _V1, headers=headers, json=_request_body(_PUBLIC, stream=False, tools=[_SEARCH, _tool()], tool_choice=choice)
    )
    assert response.status_code == 200 and "hi from grok" in response.text
    (call,) = fake_relay.calls
    assert call.payload["tool_choice"] == {**choice, "tools": [permitted]}


@pytest.mark.parametrize("cancel", [True, False], ids=["disconnect", "late-success"])
async def test_interrupted_or_late_tool_schema_cannot_replace_the_last_accepted_baseline(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    caplog: pytest.LogCaptureFixture,
    fake_relay: _FakeRelay,
    cancel: bool,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key_id, headers = await _key(async_client, "overlap", assignedSourceIds=[source_id], weeklyTokenLimit=1000000)
    headers["thread-id"] = _SEED
    caplog.set_level(logging.INFO, logger=_LOG)
    fake_relay.events = _success_events()

    async def submit(kind: str) -> None:
        response = await async_client.post(
            _V1, headers=headers, json=_request_body(_PUBLIC, stream=False, tools=[_tool(kind)])
        )
        assert response.status_code == 200 and "hi from grok" in response.text

    await submit("string")
    held = _AsgiStream(
        app=_app(async_client),
        path=_NATIVE,
        headers=headers,
        body=json.dumps(_request_body(_PUBLIC, stream=True, tools=[_tool("number")])).encode(),
    )
    hold = _RelayHold()
    fake_relay.hold_first_event = hold
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        pending = group.create_task(held.run())
        try:
            await hold.entered.wait()
            fake_relay.hold_first_event = None
            if cancel:
                held.disconnect()
                await asyncio.wait_for(pending, timeout=5)
            else:
                await submit("integer")
                assert not pending.done()
        finally:
            hold.set()
    await submit("string" if cancel else "integer")
    statuses = sorted(r.status for r in await _reservations(key_id))
    assert statuses == (["finalized", "finalized", "released"] if cancel else ["finalized"] * 4)
    assert get_source_bulkhead().in_flight(source_id) == 0
    assert fake_relay.started == fake_relay.finished == (3 if cancel else 4)
    labels = [line.split()[1] for line in _observations(caplog)]
    assert len(labels) == (2 if cancel else 4)
    assert labels[0] == "schema=first" and labels[-1] == "schema=unchanged"


@pytest.mark.parametrize("reported", [False, -1, 1001, "800", 0, 1000])
async def test_cache_diagnostic_distinguishes_invalid_from_explicit_zero(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    caplog: pytest.LogCaptureFixture,
    fake_relay: _FakeRelay,
    reported: object,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _, headers = await _key(async_client, "counts", assignedSourceIds=[source_id])
    caplog.set_level(logging.INFO, logger=_LOG)
    frames = _events(1, None)
    frames[-1]["response"]["usage"]["input_tokens_details"] = {"cached_tokens": reported}
    fake_relay.events = [grok.GrokStreamEvent(e["type"], e) for e in frames]
    result = await async_client.post(
        _V1, headers={**headers, "thread-id": _SEED}, json=_request_body(_PUBLIC, tools=[_tool()], stream=False)
    )
    assert result.status_code == 200 and result.json()["status"] == "completed"
    (line,) = _observations(caplog)
    expected = str(reported) if type(reported) is int and 0 <= reported <= 1000 else "unknown"
    assert line == f"grok_tools schema=first input_tokens=1000 cached_tokens={expected}"
