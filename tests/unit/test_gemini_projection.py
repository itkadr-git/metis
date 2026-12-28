from __future__ import annotations

import json
from typing import Any

import pytest

from app.core.utils.sse import parse_sse_data_json
from app.modules.model_sources import gemini_projection as projection
from app.modules.model_sources.forwarding import ModelSourceForwardingError, SourceUsage, SourceUsageHolder
from app.modules.model_sources.gemini_tools import GeminiToolHistory
from tests.unit.test_gemini_tools import _SCOPE, _event, _part, _request, _result

pytestmark = pytest.mark.unit


def _projector() -> tuple[projection.GeminiResponsesProjector, GeminiToolHistory, SourceUsageHolder]:
    history = GeminiToolHistory()
    holder = SourceUsageHolder()
    return projection.GeminiResponsesProjector(history, history.prepare(_SCOPE, _request()), holder), history, holder


def _chunk(*parts: Any) -> dict[str, Any]:
    return {"candidates": [{"content": {"role": "model", "parts": list(parts)}}]}


def _events(frames: list[bytes]) -> list[dict[str, Any]]:
    events = [parse_sse_data_json(frame.decode()) for frame in frames]
    assert all(events)
    assert [event["sequence_number"] for event in events if event] == list(range(len(events)))
    assert events[0] and events[0]["type"] == "response.created"
    return [event for event in events if event]


def test_first_text_arrives_early_and_usage_trailer_replaces_previous_sample() -> None:
    p, _, holder = _projector()
    first = _chunk({"thought": True, "text": "private"}, {"text": "При"})
    first["usageMetadata"] = {"promptTokenCount": 7, "candidatesTokenCount": 1, "cachedContentTokenCount": 4}
    frames = p.feed(first)
    assert _events(frames)[-1]["delta"] == "При"
    assert holder.terminal_kind is None and holder.delta_chars == 3
    frames += p.feed(_event({"text": "вет!"}, {"text": "", "thoughtSignature": "private"}))
    assert holder.terminal_kind is None
    frames += p.feed({"usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 2, "thoughtsTokenCount": 1}})
    frames += p.finish()
    events = _events(frames)
    assert b"private" not in b"".join(frames)
    assert [e["type"] for e in events] == [
        "response.created",
        "response.output_item.added",
        "response.content_part.added",
        "response.output_text.delta",
        "response.output_text.delta",
        "response.output_text.done",
        "response.content_part.done",
        "response.output_item.done",
        "response.completed",
    ]
    result = p.completion()
    assert result.payload == events[-1]["response"]
    assert result.payload["model"] == _SCOPE.public_model
    assert result.payload["id"] == holder.response_id == events[0]["response"]["id"]
    assert result.usage == holder.usage == SourceUsage(7, 3, reasoning_tokens=1)
    assert holder.terminal_kind == "completed" and holder.delta_chars == 7
    (item,) = events[-1]["response"]["output"]
    assert item == events[-2]["item"] and item["id"] == events[1]["item"]["id"]
    assert item["content"][0]["text"] == "Привет!"
    assert p.tool_step is None and not p.finish()


@pytest.mark.parametrize("reason", ["STOP", "MAX_TOKENS"])
def test_single_json_object_and_explicit_cache_zero(reason: str) -> None:
    p, _, holder = _projector()
    data = _event({"text": "x"}, reason=reason)
    data["usageMetadata"] = {"promptTokenCount": 9, "candidatesTokenCount": 3, "cachedContentTokenCount": 0}
    events = _events(p.feed(data) + p.finish())
    expected = "incomplete" if reason == "MAX_TOKENS" else "completed"
    assert events[-1]["type"] == "response." + expected and holder.terminal_kind == expected
    assert p.completion().usage == SourceUsage(9, 3, cache_reported=True)
    assert p.completion().payload["incomplete_details"] == (
        {"reason": "max_output_tokens"} if expected == "incomplete" else None
    )


@pytest.mark.parametrize(
    "chunks",
    [
        [],
        [{}],
        [{"error": {"message": "secret-marker"}}],
        [{"promptFeedback": {"blockReason": "SAFETY"}}],
        [_chunk({"text": "partial"})],
        [_event({"text": "hi"}, reason="MALFORMED_FUNCTION_CALL")],
        [_event({"text": "secret-marker"}, reason="SAFETY")],
        [_event({"text": "secret-marker"}, {"unknown": 1})],
        [_event({"text": "\ud800"})],
        [_event({"text": ""})],
        [_event({"thought": True, "text": "secret-marker"})],
        [_event(_part(), reason="MAX_TOKENS")],
        [_chunk(_part())],
        [_event({"functionCall": {"name": "lookup"}})],
        [_event(_part()), {"error": {"code": 429, "message": "secret-marker"}}],
        [_event(_part()), _event({"text": "second"})],
        [_event(_part()), _chunk({"text": "late"})],
        [_event(_part()), {"usageMetadata": "broken"}],
        [_event(_part()) | {"usageMetadata": {}}],
        [_event(_part()) | {"usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": -1}}],
        [_event(_part()) | {"usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 2, "totalTokenCount": 1}}],
        [_event(_part()) | {"error": {"message": "secret-marker"}}],
        [{"candidates": _event(_part())["candidates"] * 2}],
        [{"candidates": [{"index": True, "finishReason": "STOP"}]}],
        [_chunk({"text": "ok"}) | {"responseId": "one"}, _event(_part()) | {"responseId": "two"}],
    ],
)
def test_failed_exchange_has_one_fixed_terminal_and_no_tool(chunks: list[dict[str, Any]]) -> None:
    p, _, holder = _projector()
    frames = [frame for chunk in chunks for frame in p.feed(chunk)] + p.finish()
    events = _events(frames)
    assert [
        e["type"] for e in events if e["type"] in {"response.completed", "response.incomplete", "response.failed"}
    ] == ["response.failed"]
    assert all(
        term not in b"".join(frames) for term in (b"function_call", b"secret-marker", b"native-id", b"thoughtSignature")
    )
    assert holder.terminal_kind == "failed" and holder.terminal_failure is not None and p.tool_step is None
    with pytest.raises(ModelSourceForwardingError) as caught:
        p.completion()
    assert caught.value.upstream_status_code == 200 and caught.value.status_code == holder.terminal_failure.status_code
    assert caught.value.payload["error"] == events[-1]["response"]["error"]
    assert "secret-marker" not in str(caught.value)
    assert p.feed(_event({"text": "late"})) == p.finish() == []


def test_parallel_calls_wait_for_eof_and_keep_the_exact_signed_step() -> None:
    p, history, holder = _projector()
    parts: list[dict[str, Any]] = [
        {"text": "one", "thoughtSignature": "opaque"},
        {"text": "two"},
        _part("a"),
        {"functionCall": {"name": "lookup", "id": "b"}},
        {"text": "tail"},
    ]
    original = json.loads(json.dumps(parts))
    frames = p.feed(_chunk(*parts[:2])) + p.feed(_chunk(parts[2])) + p.feed(_event(*parts[3:]))
    assert b"function_call" not in b"".join(frames) and p.tool_step is None
    parts[2]["functionCall"]["id"] = "late-change"
    events = _events(frames + p.finish())
    assert holder.terminal_kind == "completed" and p.tool_step is not None
    output = events[-1]["response"]["output"]
    assert output == p.completion().payload["output"] == p.tool_step.output
    assert [e["item"] for e in events if e["type"] == "response.output_item.done"] == output
    assert [e["item"]["id"] for e in events if e["type"] == "response.output_item.added"] == [
        item["id"] for item in output
    ]
    calls = [item for item in output if item["type"] == "function_call"]
    assert len(calls) == 2
    assert [e["arguments"] for e in events if e["type"] == "response.function_call_arguments.done"] == [
        c["arguments"] for c in calls
    ]
    history.commit(_SCOPE, p.tool_step)
    turn = history.prepare(_SCOPE, _request(*output, _result(calls[1]), _result(calls[0])))
    assert turn.contents[1] == {"role": "model", "parts": original}


def test_fragmented_text_uses_one_output_slot_before_a_signed_tool() -> None:
    p, history, _ = _projector()
    pieces = [{"text": "a", "thought": False} for _ in range(129)]
    frames = [frame for part in pieces for frame in p.feed(_chunk(part))]
    frames.extend(p.feed(_event(_part())))
    frames.extend(p.finish())
    message, call = _events(frames)[-1]["response"]["output"]
    assert message["content"][0]["text"] == "a" * 129 and p.tool_step is not None
    history.commit(_SCOPE, p.tool_step)
    replay = history.prepare(_SCOPE, _request(message, call, _result(call)))
    assert replay.contents[1] == {"role": "model", "parts": [*pieces, _part()]}


def test_oversized_call_batch_remains_unavailable() -> None:
    p, _, holder = _projector()
    frames = p.feed(_event(*(_part(str(i)) for i in range(129)))) + p.finish()
    assert _events(frames)[-1]["type"] == "response.failed"
    assert p.tool_step is None and holder.first_output_item_seen is False


def test_no_stale_usage_or_tool_on_malformed_trailer() -> None:
    p, _, holder = _projector()
    frames = p.feed(_event(_part()) | {"usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 2}})
    frames += p.feed({"usageMetadata": {}}) + p.finish()
    assert _events(frames)[-1]["type"] == "response.failed"
    assert holder.usage is None and p.tool_step is None


def test_excessive_or_malformed_data_never_produces_a_partial_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(projection, "GEMINI_MAX_PARTS", 2)
    p, _, holder = _projector()
    frames = p.feed(_chunk(_part())) + p.feed(_event({"text": "x"}, {"text": "y"})) + p.finish()
    assert _events(frames)[-1]["type"] == "response.failed" and holder.terminal_kind == "failed"
    assert p.tool_step is None and b"function_call" not in b"".join(frames)
