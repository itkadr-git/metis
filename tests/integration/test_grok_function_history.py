"""Stateless Grok conversations through the public HTTP routes and a local SSE provider."""

from __future__ import annotations

import json
from typing import Any

import pytest
from aiohttp import web
from httpx import AsyncClient, Response

from app.core.clients import grok
from app.core.utils.sse import format_sse_event, parse_sse_data_json
from app.modules.account_providers.serving import ProviderServingPool
from app.modules.proxy.source_admission import get_source_bulkhead
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_grok_client_catalog import _PRIVATE, _PUBLIC, _configure, _key, _mapping
from tests.integration.test_grok_route_failures import _install_transport
from tests.integration.test_grok_subscription_responses import (
    _drain,
    _FakeRelay,
    _reservations,
    _source_rows,
    _success_events,
)
from tests.integration.test_grok_subscription_responses import fake_relay as fake_relay
from tests.integration.test_grok_subscription_responses import grok_pool as grok_pool

pytestmark = pytest.mark.integration
_V1 = "/v1/responses"
_NATIVE = "/backend-api/codex/responses"
_NAMES = ("echo_marker", "measure_marker")
_TOOLS = [
    {
        "type": "function",
        "name": name,
        "parameters": {"type": "object", "properties": {"marker": {"type": "string"}}, "required": ["marker"]},
    }
    for name in _NAMES
]


def _calls(marker: str) -> list[dict[str, Any]]:
    return [
        {
            "id": f"item-{i}",
            "type": "function_call",
            "name": name,
            "arguments": json.dumps({"marker": marker if i == 0 else marker.lower()}),
            "call_id": f"call-{i}",
            "status": "completed",
        }
        for i, name in enumerate(_NAMES)
    ]


def _message(text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text}],
    }


def _events_for_turn(response_id: str, output: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    base = {"id": response_id, "object": "response", "model": _PRIVATE}
    events: list[dict[str, Any]] = []
    if mode != "terminal-only":
        events.append({"type": "response.created", "response": {**base, "status": "in_progress", "output": []}})
    if output[0]["type"] == "function_call":
        if mode in ("full", "added-only"):
            for i, item in enumerate(output):
                events.append(
                    {
                        "type": "response.output_item.added",
                        "output_index": i,
                        "item": {**item, "arguments": "", "status": "in_progress"},
                    }
                )
            if mode == "full":
                for part in (slice(None, 5), slice(5, None)):
                    for i, item in reversed(list(enumerate(output))):
                        events.append(
                            {
                                "type": "response.function_call_arguments.delta",
                                "item_id": item["id"],
                                "output_index": i,
                                "delta": item["arguments"][part],
                            }
                        )
        if mode in ("full", "done-only"):
            for i, item in enumerate(output):
                events.append({"type": "response.output_item.done", "output_index": i, "item": item})
    result = {
        **base,
        "status": "completed",
        "output": output,
        "usage": {"input_tokens": 30, "output_tokens": 5, "total_tokens": 35},
    }
    events.append({"type": "response.completed", "response": result})
    return [{**event, "sequence_number": index} for index, event in enumerate(events)]


def _read_turn(response: Response, *, stream: bool) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    assert response.status_code == 200 and _PRIVATE not in response.text
    if not stream:
        assert response.headers["content-type"].startswith("application/json")
        return response.json(), []
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [event for block in response.text.split("\n\n") if (event := parse_sse_data_json(block))]
    terminals = [e for e in events if e.get("type") in grok.GROK_TERMINAL_EVENT_TYPES]
    assert len(terminals) == 1 and terminals[0]["type"] == "response.completed"
    terminal = terminals[0]["response"]
    assert isinstance(terminal, dict)
    return terminal, events


def _check_stream_calls(events: list[dict[str, Any]], calls: list[dict[str, Any]]) -> None:
    opened: dict[int, dict[str, Any]] = {}
    closed: dict[int, dict[str, Any]] = {}
    parts: dict[int, str] = {}
    sequence = [e["sequence_number"] for e in events if "sequence_number" in e]
    assert sequence == sorted(set(sequence))
    for event in events:
        kind = event["type"]
        if kind == "response.output_item.added":
            index, item = event["output_index"], event["item"]
            assert index not in opened
            assert all(item[field] == calls[index][field] for field in ("id", "call_id", "name", "type"))
            opened[index] = item
            parts[index] = item["arguments"]
        elif kind in ("response.function_call_arguments.delta", "response.function_call_arguments.done"):
            index = event["output_index"]
            assert event["item_id"] == opened[index]["id"] and index not in closed
            if kind.endswith(".delta"):
                parts[index] += event["delta"]
            else:
                assert event["arguments"].startswith(parts[index])
                parts[index] = event["arguments"]
        elif kind == "response.output_item.done":
            index = event["output_index"]
            assert index in opened and index not in closed
            assert event["item"]["arguments"].startswith(parts[index])
            closed[index] = event["item"]
    assert closed == dict(enumerate(calls))
    assert [event["type"] for event in events if event["type"].startswith("response.")][-1] == "response.completed"
    assert len(opened) == len(closed) == 2


@pytest.mark.parametrize(("path", "transport"), [(_V1, "http"), (_NATIVE, "auto")])
async def test_two_tools_and_reverse_outputs_over_http(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    grok_pool: ProviderServingPool,
    path: str,
    transport: str,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _install_transport(monkeypatch, transport)
    received: list[dict[str, Any]] = []
    outbound: list[dict[str, Any]] = []

    async def upstream(request: web.Request) -> web.Response:
        assert request.path == "/v1/responses"
        received.append(await request.json())
        wire = "".join(format_sse_event(frame) for frame in outbound)
        return web.Response(text=wire, content_type="text/event-stream")

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(grok, "GROK_CLI_CHAT_PROXY_BASE_URL", await start(upstream))
        for stream, marker in ((False, "LIME-27"), (True, "MINT-28")):
            key_id, headers = await _key(async_client, marker, assignedSourceIds=[source_id], weeklyTokenLimit=100000)
            calls = _calls(marker)
            history: list[dict[str, Any]] = []
            instructions = "Действуй по истории."
            for turn, output in enumerate(([_message("Запомнил")], calls, [_message(f"{marker}:7")])):
                if turn < 2:
                    text = f"Запомни метку {marker}" if turn == 0 else "Верни метку и длину через инструменты."
                    history.append({"role": "user", "content": [{"type": "input_text", "text": text}]})
                else:
                    history.extend(
                        [
                            {
                                "type": "function_call_output",
                                "call_id": calls[1]["call_id"],
                                "output": [{"type": "input_text", "text": "7"}],
                            },
                            {"type": "function_call_output", "call_id": calls[0]["call_id"], "output": marker},
                        ]
                    )
                response_id = f"resp-{marker}-{turn}"
                outbound = _events_for_turn(response_id, output, "full")
                body = {
                    "model": _PUBLIC,
                    "stream": stream,
                    "instructions": instructions,
                    "input": history,
                    "tools": _TOOLS,
                    "tool_choice": "auto",
                    "parallel_tool_calls": True,
                }
                before = len(received)
                result, events = _read_turn(await async_client.post(path, headers=headers, json=body), stream=stream)
                assert len(received) == before + 1
                wire = received[-1]
                assert wire["stream"] is True and wire["model"] == _PRIVATE
                for field in ("input", "instructions", "tools", "tool_choice", "parallel_tool_calls"):
                    assert wire[field] == body[field]
                assert result["id"] == response_id and result["model"] == _PUBLIC and result["output"] == output
                if stream and turn == 1:
                    _check_stream_calls(events, calls)
                    assert len([e for e in events if e["type"] == "response.function_call_arguments.delta"]) == 4
                history.extend(result["output"])
            await _drain(async_client)
            rows = [r for r in await _source_rows(source_id) if r.api_key_id == key_id]
            assert sorted(r.request_id for r in rows) == [f"resp-{marker}-{turn}" for turn in range(3)]
            assert all((r.status, r.model, r.upstream_transport) == ("success", _PUBLIC, "grok_cli_http") for r in rows)
            assert [(r.status, r.input_tokens, r.output_tokens) for r in await _reservations(key_id)] == [
                ("finalized", 30, 5)
            ] * 3
    assert len(received) == 6 and get_source_bulkhead().in_flight(source_id) == 0


def _sparse_frames(calls: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    sparse_args = mode in (
        "delta-without-added",
        "only-index",
        "only-id",
        "contradictory",
        "partial-conflict",
        "late-delta",
    )
    frames = _events_for_turn("resp-sparse", calls, "full" if sparse_args else mode)
    if mode == "delta-without-added":
        return [event for event in frames if event["type"] != "response.output_item.added"]
    for event in frames:
        if event["type"] != "response.function_call_arguments.delta":
            continue
        if mode == "only-index":
            event.pop("item_id")
        elif mode == "only-id":
            event.pop("output_index")
        elif mode == "contradictory" or (mode == "partial-conflict" and event["sequence_number"] == 4):
            event["item_id"] = calls[1 - event["output_index"]]["id"]
    if sparse_args:
        for i, call in enumerate(calls):
            args_done = {"type": "response.function_call_arguments.done", "arguments": call["arguments"]}
            if mode != "only-id":
                args_done["output_index"] = i
            if mode != "only-index":
                args_done["item_id"] = call["id"]
            frames.insert(-3, args_done)
    if mode == "late-delta":
        frames.insert(
            -1,
            {"type": "response.function_call_arguments.delta", "item_id": "item-0", "output_index": 0, "delta": "late"},
        )
    return frames


@pytest.mark.parametrize(
    "mode",
    [
        "terminal-only",
        "done-only",
        "added-only",
        "delta-without-added",
        "only-index",
        "only-id",
        "contradictory",
        "partial-conflict",
        "late-delta",
    ],
)
@pytest.mark.parametrize("path", [_V1, _NATIVE])
async def test_sparse_function_events_form_one_streamed_call_per_id(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    path: str,
    mode: str,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key_id, headers = await _key(async_client, mode, assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    calls = _calls("LIME-27")
    frames = _sparse_frames(calls, mode)
    fake_relay.events = [grok.GrokStreamEvent(e["type"], e) for e in frames]
    body = {"model": _PUBLIC, "input": "Call both functions", "tools": _TOOLS, "stream": True}
    result, events = _read_turn(await async_client.post(path, headers=headers, json=body), stream=True)
    assert result["output"] == calls and result["model"] == _PUBLIC
    _check_stream_calls(events, calls)
    deltas = [e for e in events if e["type"] == "response.function_call_arguments.delta"]
    if mode in ("only-index", "only-id", "late-delta"):
        assert [e["output_index"] for e in deltas] == [1, 0, 1, 0]
        for i, call in enumerate(calls):
            assert "".join(e["delta"] for e in deltas if e["output_index"] == i) == call["arguments"]
        finals = [e for e in events if e["type"] == "response.function_call_arguments.done"]
        assert [(e["output_index"], e["item_id"], e["arguments"]) for e in finals] == [
            (i, call["id"], call["arguments"]) for i, call in enumerate(calls)
        ]
    elif mode in ("delta-without-added", "contradictory"):
        assert not deltas
    elif mode == "partial-conflict":
        assert all(e["output_index"] != 0 for e in deltas)
    assert fake_relay.started == fake_relay.finished == 1
    assert [r.status for r in await _reservations(key_id)] == ["finalized"]


@pytest.mark.parametrize("status", ["failed", "incomplete"])
async def test_grok_unsuccessful_terminal_does_not_invent_tool_events(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    status: str,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    key_id, headers = await _key(async_client, status, assignedSourceIds=[source_id], weeklyTokenLimit=100000)
    frames = _events_for_turn("resp-unfinished", _calls("LIME-27"), "terminal-only")
    final = frames[-1]
    final["type"] = f"response.{status}"
    final["response"]["status"] = status
    fake_relay.events = [grok.GrokStreamEvent(final["type"], final)]
    body = {"model": _PUBLIC, "input": "Call both functions", "tools": _TOOLS, "stream": True}
    response = await async_client.post(_V1, headers=headers, json=body)
    events = [event for block in response.text.split("\n\n") if (event := parse_sse_data_json(block))]
    assert [event["type"] for event in events] == ["response.created", f"response.{status}"]
    assert fake_relay.started == fake_relay.finished == 1
    assert [r.status for r in await _reservations(key_id)] == ["released" if status == "failed" else "finalized"]


@pytest.mark.parametrize("path", [_V1, _NATIVE])
async def test_grok_preserves_converted_messages_and_rejects_replacement_by_overrides(
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fake_relay: _FakeRelay,
    grok_pool: ProviderServingPool,
    path: str,
) -> None:
    source_id = await _configure(async_client, monkeypatch)
    _, headers = await _key(async_client, "converted", assignedSourceIds=[source_id])
    calls = _calls("LIME-27")
    metadata = {
        "upstream_model": _PRIVATE,
        "source_request_overrides": {
            "input": [{"type": "function_call_output", "call_id": "unrelated", "output": "wrong"}],
            "messages": [],
            "instructions": "wrong",
            "tools": [],
            "parallel_tool_calls": False,
            "tool_choice": "none",
            "conversation": "conv_other",
            "previous_response_id": "resp_other",
            "options": {"temperature": 0.1},
        },
    }
    patched = await async_client.patch(
        f"/api/model-sources/{source_id}", json={"models": [_mapping(rawMetadataJson=json.dumps(metadata))]}
    )
    assert patched.status_code == 200
    fake_relay.events = _success_events()
    body = {
        "model": _PUBLIC,
        "stream": False,
        "messages": [
            {"role": "system", "content": "Keep history"},
            {"role": "user", "content": "Remember"},
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": c["call_id"],
                        "type": "function",
                        "function": {"name": c["name"], "arguments": c["arguments"]},
                    }
                    for c in calls
                ],
            },
            {"role": "tool", "tool_call_id": "call-1", "content": "7"},
            {"role": "tool", "toolCallId": "call-0", "content": "LIME-27"},
        ],
        "options": {"keep": True},
        "tools": _TOOLS,
        "tool_choice": "auto",
        "parallel_tool_calls": True,
    }
    response = await async_client.post(path, headers=headers, json=body)
    assert response.status_code == 200
    (call,) = fake_relay.calls
    wire = call.payload
    assert wire["options"] == {"keep": True, "temperature": 0.1}
    assert wire["instructions"] == "Keep history" and wire["tools"] == _TOOLS
    assert wire["parallel_tool_calls"] is True and wire["tool_choice"] == "auto"
    assert all(field not in wire for field in ("messages", "conversation", "previous_response_id"))
    assert [item["call_id"] for item in wire["input"][1:]] == ["call-0", "call-1", "call-1", "call-0"]
    assert [item["output"] for item in wire["input"][-2:]] == ["7", "LIME-27"]
    for field in ("messages", "tools", "tool_choice", "parallel_tool_calls"):
        body.pop(field)
    body["input"] = "Plain text"
    assert (await async_client.post(path, headers=headers, json=body)).status_code == 200
    assert all(
        field not in fake_relay.calls[-1].payload
        for field in ("tools", "tool_choice", "parallel_tool_calls", "messages", "conversation")
    )
