from __future__ import annotations

import json
from typing import Any

import pytest

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.openai.v1_requests import V1ResponsesRequest
from app.modules.model_sources import gemini_tools
from app.modules.model_sources.forwarding import SourceUsageHolder
from app.modules.model_sources.gemini_projection import GeminiResponsesProjector
from app.modules.model_sources.gemini_tools import GeminiProjectionError, GeminiToolHistory
from tests.unit.test_gemini_tools import _SCOPE, _event, _part, _request, _result

pytestmark = pytest.mark.unit

_LOOKUP = {"type": "function", "name": "lookup"}
_OTHER = {"type": "function", "name": "other"}
_NAMED = {"type": "function", "name": "lookup"}
_USER = {"role": "user", "content": "A"}
_REPLY = {"role": "assistant", "content": "B"}
_FOLLOW = {"role": "user", "content": "C"}


@pytest.mark.parametrize("route", ["native", "v1", "messages"])
@pytest.mark.parametrize("stream", [True, False])
def test_normalized_dialogue_and_controls(route: str, stream: bool) -> None:
    items = [{"role": "system", "content": "system"}, {"role": "developer", "content": "rules"}, _USER, _REPLY, _FOLLOW]
    data = {
        "instructions": "task",
        "model": _SCOPE.public_model,
        "messages" if route == "messages" else "input": items,
        "metadata": {"caller": "local"},
        "prompt_cache_key": "private",
        "user": "tenant",
        "stream": stream,
        "max_output_tokens": 119,
        "temperature": 0,
        "top_p": 0.9,
        "stop": ["STOP", "END"],
    }
    req = (
        ResponsesRequest.model_validate(data)
        if route == "native"
        else V1ResponsesRequest.model_validate(data).to_responses_request()
    )
    turn = GeminiToolHistory().prepare(_SCOPE, req)
    assert turn.body == {
        "systemInstruction": {"parts": [{"text": "task\nsystem\nrules"}]},
        "contents": [
            {"role": role, "parts": [{"text": text}]} for role, text in (("user", "A"), ("model", "B"), ("user", "C"))
        ],
        "generationConfig": {"maxOutputTokens": 119, "temperature": 0, "topP": 0.9, "stopSequences": ["STOP", "END"]},
    }
    assert "private" not in repr(turn)


def test_ordered_declarations_and_parts_are_detached() -> None:
    schema = {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
        "additionalProperties": False,
    }
    lookup = {**_LOOKUP, "description": "Выбрать", "parameters": schema, "strict": False}
    items = [{"role": "user", "content": [{"type": "input_text", "text": "a"}, {"type": "input_text", "text": "b"}]}]
    req = _request(input=items, instructions="", tools=[_OTHER, lookup], tool_choice="auto")
    turn = GeminiToolHistory().prepare(_SCOPE, req)
    expected = {
        "contents": [{"role": "user", "parts": [{"text": "a"}, {"text": "b"}]}],
        "tools": [
            {
                "functionDeclarations": [
                    {"name": "other", "description": "other"},
                    {"name": "lookup", "description": "Выбрать", "parametersJsonSchema": schema},
                ]
            }
        ],
        "toolConfig": {"functionCallingConfig": {"mode": "AUTO"}},
    }
    assert turn.body == expected
    snapshot = json.dumps(expected, ensure_ascii=False)
    req.tools.clear()
    schema.clear()
    turn.body.clear()
    turn.contents[0].clear()
    assert turn.body == json.loads(snapshot)


@pytest.mark.parametrize("choice", ["required", _NAMED])
def test_required_call_restricts_selection_and_forbids_plain_success(choice: Any) -> None:
    history = GeminiToolHistory()
    turn = history.prepare(_SCOPE, _request(tools=[_LOOKUP, _OTHER], tool_choice=choice))
    config: dict[str, Any] = {"mode": "ANY"}
    if choice == _NAMED:
        config["allowedFunctionNames"] = ["lookup"]
        wrong = _part()
        wrong["functionCall"]["name"] = "other"
        with pytest.raises(GeminiProjectionError):
            history.stage(turn, _event(wrong))
    assert turn.body["toolConfig"] == {"functionCallingConfig": config}
    holder = SourceUsageHolder()
    projector = GeminiResponsesProjector(history, turn, holder)
    projector.feed(_event({"text": "ordinary"}))
    projector.finish()
    assert holder.terminal_kind == "failed" and projector.tool_step is None


@pytest.mark.parametrize(
    "override",
    [
        {"tools": [], "tool_choice": "required"},
        {"tool_choice": {"type": "function", "name": "unlisted"}},
        {"tool_choice": _NAMED | {"extra": "x"}},
        {"tools": [_LOOKUP, _LOOKUP]},
        {"tools": [_LOOKUP | {"strict": True}]},
        {"tools": [_LOOKUP | {"strict": 0}]},
        {"tools": [_LOOKUP | {"description": False}]},
        {"tools": [_LOOKUP | {"parameters": {"type": "array"}}]},
        {"tools": [_LOOKUP | {"parameters": {"type": "object", "properties": []}}]},
        {"tools": [_LOOKUP | {"parameters": {"type": "object", "required": "x"}}]},
        {"tools": [_LOOKUP | {"parameters": {"type": "object", "properties": {"x": 1}}}]},
        {"tools": [_LOOKUP | {"parameters": {"type": "object", "required": ["a", "a"]}}]},
        {"tools": [_LOOKUP | {"parameters": {"type": "object", "properties": {"x": {"default": float("inf")}}}}]},
        {"tools": [_LOOKUP | {"unknown": True}]},
        {"tools": [{"type": "web_search"}]},
        {"input": [_USER, {"role": "developer", "content": "late"}, _FOLLOW]},
        {"input": [_USER, {"role": "system", "content": "late"}, _FOLLOW]},
        {"input": [_USER, _REPLY]},
        {"input": [_REPLY, _USER]},
        {"input": "   "},
        {"input": [{"role": "developer", "content": "context only"}]},
        {"input": [_USER, {"role": "assistant", "content": "text", "thoughtSignature": "private"}, _FOLLOW]},
        {"input": [_USER, {"role": "assistant", "content": "text", "status": "in_progress"}, _FOLLOW]},
        {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": "https://example.invalid/x"}]}]},
        {"input": [{"role": "user", "type": "additional_tools", "content": "x"}]},
        {"instructions": "\ud800"},
        {"max_output_tokens": True},
        {"max_output_tokens": 0},
        {"max_output_tokens": 2**35},
        {"temperature": True},
        {"temperature": float("nan")},
        {"temperature": 3},
        {"top_p": -1},
        {"top_p": "1"},
        {"stop": ["x"] * 6},
        {"stop": ["x", ""]},
        {"stop": 3},
        {"text": {"format": {"type": "json_object"}}},
        {"reasoning": {"effort": "high"}},
        {"truncation": "auto"},
        {"service_tier": "priority"},
        {"generationConfig": {"temperature": 0}},
        {"cachedContent": "foreign"},
        {"toolConfig": {}},
    ],
)
def test_bad_request_is_refused_locally(override: dict[str, Any]) -> None:
    req = _request(**override)
    with pytest.raises(ClientPayloadError) as caught:
        GeminiToolHistory().prepare(_SCOPE, req)
    assert caught.value.param and "private" not in str(caught.value)


def test_body_bound_includes_instructions_and_declarations(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gemini_tools, "_MAX_HISTORY_BYTES", 250)
    for options in ({"instructions": "a" * 240}, {"tools": [_LOOKUP | {"description": "b" * 240}]}):
        with pytest.raises(ClientPayloadError):
            GeminiToolHistory().prepare(_SCOPE, _request(**options))


def test_v1_messages_can_continue_a_signed_step_without_a_responses_item_type() -> None:
    history = GeminiToolHistory()
    user = {"role": "user", "content": "weather"}
    body = {"model": _SCOPE.public_model, "tools": [_LOOKUP], "instructions": "answer"}

    def normalize(*messages: dict[str, Any]) -> ResponsesRequest:
        return V1ResponsesRequest.model_validate({**body, "messages": [user, *messages]}).to_responses_request()

    turn = history.prepare(_SCOPE, normalize())
    event = _event({"text": "checking"}, _part())
    step = history.stage(turn, event)
    history.commit(_SCOPE, step)
    _, call = step.output
    assistant = {
        "role": "assistant",
        "content": "checking",
        "tool_calls": [
            {
                "type": "function",
                "id": call["call_id"],
                "function": {"name": call["name"], "arguments": call["arguments"]},
            }
        ],
    }
    result = {"role": "tool", "tool_call_id": call["call_id"], "content": "sunny"}
    replay = history.prepare(_SCOPE, normalize(assistant, result))
    assert replay.contents[1] == event["candidates"][0]["content"]
    assert replay.contents[2] == {
        "role": "user",
        "parts": [{"functionResponse": {"name": "lookup", "id": "native-id", "response": {"result": "sunny"}}}],
    }
    with pytest.raises(ClientPayloadError):
        history.prepare(_SCOPE, normalize({**assistant, "content": "edited"}, result))


def test_text_prefix_cannot_be_substituted_for_a_signed_message() -> None:
    history = GeminiToolHistory()
    earlier = [_USER, _REPLY, _FOLLOW]
    turn = history.prepare(_SCOPE, _request(input=earlier))
    step = history.stage(turn, _event({"text": "calling", "thoughtSignature": "opaque"}, _part()))
    history.commit(_SCOPE, step)
    message, call = json.loads(json.dumps(step.output))
    result = _result(call)
    replay = history.prepare(_SCOPE, _request(input=[*earlier, message, call, result], tool_choice="none"))
    assert replay.contents[:3] == turn.contents
    assert replay.contents[3]["role"] == "model"
    assert replay.body["toolConfig"] == {"functionCallingConfig": {"mode": "NONE"}}
    with pytest.raises(GeminiProjectionError):
        history.stage(replay, _event(_part()))
    for changed in ([*earlier, call], [*earlier, _REPLY, call], [_USER, _REPLY, _USER, message, call]):
        with pytest.raises(ClientPayloadError):
            history.prepare(_SCOPE, _request(input=[*changed, result]))
