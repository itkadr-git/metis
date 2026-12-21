"""Unit tests for the Gemini Code Assist <-> Responses translation adapter.

The adapter is pure, so these tests run the real translation in both
directions against route-normalized payload shapes: the request envelope
(the official ``converter.ts`` shape), the typed refusal table, the wrapped
non-streaming response projection and the canonical Responses SSE projector
(delta order, item ids, ``output_index`` / ``content_index`` sequences,
usage snapshots, safety blocks, malformed and truncated streams). No
network, no database, no credentials.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from typing import Any, cast

import pytest

from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_list, is_json_mapping
from app.core.utils.sse import extract_sse_event_type, parse_sse_data_json
from app.modules.model_sources.forwarding import ModelSourceForwardingError, SourceUsage
from app.modules.model_sources.gemini_responses import (
    GEMINI_REPLAY_THOUGHT_SIGNATURE,
    GeminiResponsesStreamProjector,
    build_code_assist_request,
    gemini_source_payload_refusal,
    project_code_assist_completion,
    usage_from_code_assist_usage_metadata,
)

pytestmark = pytest.mark.unit

UPSTREAM_MODEL = "gemini-2.5-pro"
PUBLIC_MODEL = "gemini/team-pro"
PNG_BYTES = b"png-bytes"
PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode()


# -- helpers ----------------------------------------------------------------------------------


def _mapping(value: JsonValue) -> Mapping[str, JsonValue]:
    """A JSON mapping assertion that also narrows the element type for ``ty``."""
    assert is_json_mapping(value)
    return value


def _items(value: JsonValue) -> list[JsonValue]:
    """A JSON array assertion that also narrows the element type for ``ty``."""
    assert is_json_list(value)
    return value


def _event(frame: str) -> dict[str, JsonValue]:
    """One projected SSE frame parsed back, with its ``event:`` header checked."""
    payload = parse_sse_data_json(frame)
    assert isinstance(payload, dict)
    assert extract_sse_event_type(frame) == payload.get("type")
    return payload


def _events(frames: list[str]) -> list[dict[str, JsonValue]]:
    return [_event(frame) for frame in frames]


def _project(frames: list[dict[str, JsonValue]]) -> list[dict[str, JsonValue]]:
    projector = GeminiResponsesStreamProjector(public_model=PUBLIC_MODEL)
    projected: list[dict[str, JsonValue]] = []
    for wrapped in frames:
        projected.extend(_events(projector.feed(wrapped)))
    projected.extend(_events(projector.finish()))
    return projected


def _types(events: list[dict[str, JsonValue]]) -> list[str]:
    types: list[str] = []
    for event in events:
        event_type = event.get("type")
        if isinstance(event_type, str):
            types.append(event_type)
    return types


def _expect_refusal(payload: dict[str, JsonValue], *, status_code: int, code: str) -> None:
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        build_code_assist_request(payload, model=UPSTREAM_MODEL, user_prompt_id="prompt-1")
    assert excinfo.value.status_code == status_code
    error = _mapping(excinfo.value.payload["error"])
    assert error.get("code") == code


def _candidate(*parts: dict[str, JsonValue], finish_reason: str | None = None) -> dict[str, JsonValue]:
    candidate_parts: list[JsonValue] = list(parts)
    candidate: dict[str, JsonValue] = {"content": {"role": "model", "parts": candidate_parts}}
    if finish_reason is not None:
        candidate["finishReason"] = finish_reason
    return candidate


_USAGE_METADATA: dict[str, JsonValue] = {
    "promptTokenCount": 100,
    "candidatesTokenCount": 50,
    "thoughtsTokenCount": 20,
    "cachedContentTokenCount": 10,
    "totalTokenCount": 170,
}


# -- request envelope -------------------------------------------------------------------------


class TestRequestEnvelope:
    def test_plain_string_input_envelope_matches_official_shape(self) -> None:
        envelope = build_code_assist_request(
            {"model": PUBLIC_MODEL, "input": "Reply exactly: OK", "stream": True},
            model=UPSTREAM_MODEL,
            user_prompt_id="prompt-1",
        )
        assert envelope == {
            "model": UPSTREAM_MODEL,
            "user_prompt_id": "prompt-1",
            "request": {"contents": [{"role": "user", "parts": [{"text": "Reply exactly: OK"}]}]},
        }

    def test_project_and_session_id_reach_the_envelope_when_known(self) -> None:
        envelope = build_code_assist_request(
            {"input": "Hi"},
            model=UPSTREAM_MODEL,
            user_prompt_id="prompt-2",
            project="proj-42",
            session_id="session-7",
        )
        assert envelope["project"] == "proj-42"
        assert "session_id" not in envelope
        request = _mapping(envelope["request"])
        assert set(request) == {"contents", "session_id"}
        assert request["session_id"] == "session-7"

    def test_route_normalized_single_user_message_is_one_user_turn(self) -> None:
        payload: dict[str, JsonValue] = {
            "input": [{"role": "user", "content": [{"type": "input_text", "text": "Hi there"}]}],
        }
        envelope = build_code_assist_request(payload, model=UPSTREAM_MODEL, user_prompt_id="p")
        request = _mapping(envelope["request"])
        assert request["contents"] == [{"role": "user", "parts": [{"text": "Hi there"}]}]

    def test_string_content_and_output_text_parts_map_onto_text_parts(self) -> None:
        payload: dict[str, JsonValue] = {
            "input": [
                {"role": "user", "content": "What changed?"},
                {"role": "assistant", "content": [{"type": "output_text", "text": "The deploy finished."}]},
                {"role": "user", "content": [{"type": "input_text", "text": "Show logs"}]},
            ],
        }
        envelope = build_code_assist_request(payload, model=UPSTREAM_MODEL, user_prompt_id="p")
        request = _mapping(envelope["request"])
        assert request["contents"] == [
            {"role": "user", "parts": [{"text": "What changed?"}]},
            {"role": "model", "parts": [{"text": "The deploy finished."}]},
            {"role": "user", "parts": [{"text": "Show logs"}]},
        ]

    def test_instructions_become_system_instruction(self) -> None:
        envelope = build_code_assist_request(
            {"instructions": "Be terse.", "input": "Hi"},
            model=UPSTREAM_MODEL,
            user_prompt_id="p",
        )
        request = _mapping(envelope["request"])
        assert request["systemInstruction"] == {"parts": [{"text": "Be terse."}]}

    def test_empty_instructions_are_omitted(self) -> None:
        envelope = build_code_assist_request(
            {"instructions": "", "input": "Hi"},
            model=UPSTREAM_MODEL,
            user_prompt_id="p",
        )
        request = _mapping(envelope["request"])
        assert "systemInstruction" not in request

    def test_adjacent_model_contents_coalesce(self) -> None:
        payload: dict[str, JsonValue] = {
            "input": [
                {"role": "assistant", "content": [{"type": "output_text", "text": "calling"}]},
                {"type": "function_call", "call_id": "call_1", "name": "f", "arguments": "{}"},
            ],
        }
        envelope = build_code_assist_request(payload, model=UPSTREAM_MODEL, user_prompt_id="p")
        request = _mapping(envelope["request"])
        contents = _items(request["contents"])
        assert len(contents) == 1
        content = _mapping(contents[0])
        assert content["role"] == "model"
        parts = _items(content["parts"])
        assert len(parts) == 2

    def test_empty_input_is_refused(self) -> None:
        _expect_refusal({"input": ""}, status_code=400, code="model_source_invalid_request")
        _expect_refusal({"input": []}, status_code=400, code="model_source_invalid_request")
        _expect_refusal({}, status_code=400, code="model_source_invalid_request")


# -- structured history refusals --------------------------------------------------------------


class TestHistoryRefusals:
    def test_previous_response_id_and_conversation_are_refused(self) -> None:
        _expect_refusal(
            {"input": "Hi", "previous_response_id": "resp_1"},
            status_code=400,
            code="model_source_continuity_unsupported",
        )
        _expect_refusal(
            {"input": "Hi", "conversation": "conv_1"}, status_code=400, code="model_source_continuity_unsupported"
        )

    def test_unknown_role_is_refused(self) -> None:
        _expect_refusal(
            {"input": [{"role": "critic", "content": "nope"}]}, status_code=400, code="model_source_history_unsupported"
        )

    def test_unknown_part_type_is_refused(self) -> None:
        _expect_refusal(
            {"input": [{"role": "user", "content": [{"type": "input_audio", "audio": "…"}]}]},
            status_code=400,
            code="model_source_history_unsupported",
        )

    def test_input_file_item_is_refused(self) -> None:
        _expect_refusal(
            {"input": [{"type": "input_file", "file_id": "file-9"}]},
            status_code=400,
            code="model_source_history_unsupported",
        )

    def test_remote_image_urls_are_refused_without_flattening(self) -> None:
        for url in ("https://example.com/cat.png", "http://example.com/cat.png", "gs://bucket/cat.png"):
            _expect_refusal(
                {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": url}]}]},
                status_code=400,
                code="model_source_history_unsupported",
            )

    def test_file_id_image_references_are_refused(self) -> None:
        _expect_refusal(
            {"input": [{"role": "user", "content": [{"type": "input_image", "file_id": "file-9"}]}]},
            status_code=400,
            code="model_source_invalid_request",
        )
        _expect_refusal(
            {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": "sediment://file-9"}]}]},
            status_code=400,
            code="model_source_history_unsupported",
        )

    def test_malformed_data_urls_are_refused(self) -> None:
        bad_urls = [
            "data:image/png;base64,not-base64!!",
            "data:image/png,raw",
            "data:,aGVsbG8=",
            "data:text/plain;base64,aGVsbG8=",
            "data:image/png;base64,",
        ]
        for url in bad_urls:
            _expect_refusal(
                {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": url}]}]},
                status_code=400,
                code="model_source_invalid_request",
            )

    def test_chat_style_tool_calls_history_is_refused(self) -> None:
        _expect_refusal(
            {
                "input": [
                    {"role": "assistant", "content": "…", "tool_calls": [{"id": "call_1", "name": "f"}]},
                ]
            },
            status_code=400,
            code="model_source_history_unsupported",
        )

    def test_refusal_function_returns_typed_error_without_raising(self) -> None:
        refusal = gemini_source_payload_refusal({"input": "Hi", "previous_response_id": "resp_1"})
        assert isinstance(refusal, ModelSourceForwardingError)
        assert refusal.status_code == 400
        assert gemini_source_payload_refusal({"input": "Hi"}) is None


# -- images -----------------------------------------------------------------------------------


class TestImages:
    def test_data_url_image_becomes_inline_data_camel_case(self) -> None:
        envelope = build_code_assist_request(
            {
                "input": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": "What is this?"},
                            {"type": "input_image", "image_url": PNG_DATA_URL},
                        ],
                    }
                ]
            },
            model=UPSTREAM_MODEL,
            user_prompt_id="p",
        )
        request = _mapping(envelope["request"])
        contents = _items(request["contents"])
        content = _mapping(contents[0])
        parts = _items(content["parts"])
        assert parts == [
            {"text": "What is this?"},
            {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(PNG_BYTES).decode()}},
        ]

    def test_nested_image_url_mapping_shape_is_supported(self) -> None:
        envelope = build_code_assist_request(
            {
                "input": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_image", "image_url": {"url": PNG_DATA_URL}},
                        ],
                    }
                ]
            },
            model=UPSTREAM_MODEL,
            user_prompt_id="p",
        )
        request = _mapping(envelope["request"])
        contents = _items(request["contents"])
        content = _mapping(contents[0])
        parts = _items(content["parts"])
        assert _mapping(parts[0])["inlineData"] == {
            "mimeType": "image/png",
            "data": base64.b64encode(PNG_BYTES).decode(),
        }


# -- function calls and results ---------------------------------------------------------------


class TestFunctionCalls:
    def test_function_call_item_becomes_native_function_call_part(self) -> None:
        envelope = build_code_assist_request(
            {
                "input": [
                    {
                        "type": "function_call",
                        "call_id": "call_9",
                        "name": "get_weather",
                        "arguments": '{"city": "Irkutsk"}',
                    }
                ]
            },
            model=UPSTREAM_MODEL,
            user_prompt_id="p",
        )
        request = _mapping(envelope["request"])
        contents = _items(request["contents"])
        content = _mapping(contents[0])
        assert content["role"] == "model"
        part = _mapping(_items(content["parts"])[0])
        assert part["functionCall"] == {"name": "get_weather", "id": "call_9", "args": {"city": "Irkutsk"}}
        assert part["thoughtSignature"] == GEMINI_REPLAY_THOUGHT_SIGNATURE

    def test_call_id_to_name_association_survives_into_function_response(self) -> None:
        envelope = build_code_assist_request(
            {
                "input": [
                    {"type": "function_call", "call_id": "call_9", "name": "get_weather", "arguments": "{}"},
                    {"type": "function_call_output", "call_id": "call_9", "output": '{"temp": -12}'},
                ],
            },
            model=UPSTREAM_MODEL,
            user_prompt_id="p",
        )
        request = _mapping(envelope["request"])
        contents = _items(request["contents"])
        response_content = contents[1]
        assert isinstance(response_content, dict)
        assert response_content["role"] == "user"
        part = _mapping(_items(response_content["parts"])[0])
        assert part["functionResponse"] == {
            "name": "get_weather",
            "id": "call_9",
            "response": {"result": '{"temp": -12}'},
        }

    def test_non_object_arguments_keep_the_raw_string(self) -> None:
        envelope = build_code_assist_request(
            {"input": [{"type": "function_call", "call_id": "c", "name": "f", "arguments": "not-json"}]},
            model=UPSTREAM_MODEL,
            user_prompt_id="p",
        )
        request = _mapping(envelope["request"])
        contents = _items(request["contents"])
        content = _mapping(contents[0])
        part = _mapping(_items(content["parts"])[0])
        assert part["functionCall"] == {"name": "f", "id": "c", "args": {"arguments": "not-json"}}

    def test_output_with_unknown_call_id_keeps_the_id(self) -> None:
        envelope = build_code_assist_request(
            {"input": [{"type": "function_call_output", "call_id": "call_lost", "output": "ok"}]},
            model=UPSTREAM_MODEL,
            user_prompt_id="p",
        )
        request = _mapping(envelope["request"])
        contents = _items(request["contents"])
        content = _mapping(contents[0])
        part = _mapping(_items(content["parts"])[0])
        function_response = _mapping(part["functionResponse"])
        assert function_response["name"] == "unknown"
        assert function_response["id"] == "call_lost"

    def test_function_call_items_without_call_id_or_name_are_refused(self) -> None:
        _expect_refusal(
            {"input": [{"type": "function_call", "name": "f", "arguments": "{}"}]},
            status_code=400,
            code="model_source_invalid_request",
        )
        _expect_refusal(
            {"input": [{"type": "function_call", "call_id": "c", "arguments": "{}"}]},
            status_code=400,
            code="model_source_invalid_request",
        )
        _expect_refusal(
            {"input": [{"type": "function_call_output", "output": "ok"}]},
            status_code=400,
            code="model_source_invalid_request",
        )


# -- tools and tool choice --------------------------------------------------------------------


class TestToolsAndToolChoice:
    def _payload(self, tools: JsonValue | None, tool_choice: JsonValue | None = None) -> dict[str, JsonValue]:
        payload: dict[str, JsonValue] = {"input": "Hi"}
        if tools is not None:
            payload["tools"] = tools
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
        return payload

    def test_function_tools_become_function_declarations(self) -> None:
        envelope = build_code_assist_request(
            self._payload(
                [
                    {
                        "type": "function",
                        "name": "get_weather",
                        "description": "Reads the weather",
                        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
                        "strict": True,
                    }
                ]
            ),
            model=UPSTREAM_MODEL,
            user_prompt_id="p",
        )
        request = _mapping(envelope["request"])
        assert request["tools"] == [
            {
                "name": "get_weather",
                "description": "Reads the weather",
                "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
            }
        ]
        assert "toolConfig" not in request

    def test_hosted_tools_are_refused(self) -> None:
        hosted = ("web_search", "file_search", "computer_use_preview", "code_interpreter", "mcp", "local_shell")
        for tool_type in hosted:
            _expect_refusal(
                self._payload([{"type": tool_type}]), status_code=400, code="model_source_tools_unsupported"
            )

    def test_tool_choice_string_modes_map_onto_function_calling_config(self) -> None:
        expected = {"auto": "AUTO", "none": "NONE", "required": "ANY"}
        for choice, mode in expected.items():
            envelope = build_code_assist_request(
                self._payload([{"type": "function", "name": "f"}], tool_choice=choice),
                model=UPSTREAM_MODEL,
                user_prompt_id="p",
            )
            request = _mapping(envelope["request"])
            assert request["toolConfig"] == {"functionCallingConfig": {"mode": mode}}

    def test_specific_function_choice_allowlists_the_function(self) -> None:
        envelope = build_code_assist_request(
            self._payload([{"type": "function", "name": "f"}], tool_choice={"type": "function", "name": "f"}),
            model=UPSTREAM_MODEL,
            user_prompt_id="p",
        )
        request = _mapping(envelope["request"])
        assert request["toolConfig"] == {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": ["f"]}}

    def test_specific_function_choice_without_tools_is_refused(self) -> None:
        _expect_refusal(
            self._payload(None, tool_choice={"type": "function", "name": "f"}),
            status_code=400,
            code="model_source_invalid_request",
        )

    def test_hosted_tool_choice_is_refused(self) -> None:
        _expect_refusal(
            self._payload([{"type": "function", "name": "f"}], tool_choice={"type": "web_search"}),
            status_code=400,
            code="model_source_tools_unsupported",
        )

    def test_mode_choices_without_tools_omit_the_config(self) -> None:
        for choice in ("auto", "none", "required"):
            envelope = build_code_assist_request(
                self._payload(None, tool_choice=choice), model=UPSTREAM_MODEL, user_prompt_id="p"
            )
            request = _mapping(envelope["request"])
            assert "toolConfig" not in request


# -- generation options -----------------------------------------------------------------------


class TestGenerationOptions:
    def _request(self, payload_extra: dict[str, JsonValue]) -> Mapping[str, JsonValue]:
        payload: dict[str, JsonValue] = {"input": "Hi"}
        payload.update(payload_extra)
        envelope = build_code_assist_request(payload, model=UPSTREAM_MODEL, user_prompt_id="p")
        return _mapping(envelope["request"])

    def _generation_config(self, payload_extra: dict[str, JsonValue]) -> Mapping[str, JsonValue]:
        config = self._request(payload_extra).get("generationConfig")
        return _mapping(config) if config is not None else {}

    def test_core_options_map_onto_generation_config(self) -> None:
        request = self._generation_config(
            {"max_output_tokens": 512, "temperature": 0.4, "top_p": 0.9, "stop": ["DONE"]}
        )
        assert request == {
            "maxOutputTokens": 512,
            "temperature": 0.4,
            "topP": 0.9,
            "stopSequences": ["DONE"],
        }

    def test_stop_string_and_list_are_accepted(self) -> None:
        assert self._generation_config({"stop": "END"})["stopSequences"] == ["END"]
        assert self._generation_config({"stop": ["A", "B"]})["stopSequences"] == ["A", "B"]

    def test_no_options_means_no_generation_config(self) -> None:
        assert "generationConfig" not in self._request({})

    def test_reasoning_effort_maps_onto_thinking_config(self) -> None:
        assert self._generation_config({"reasoning": {"effort": "high"}})["thinkingConfig"] == {"thinkingLevel": "high"}
        assert self._generation_config({"reasoning": {"effort": "medium"}})["thinkingConfig"] == {
            "thinkingLevel": "medium"
        }
        assert self._generation_config({"reasoning": {"effort": "auto"}})["thinkingConfig"] == {"thinkingBudget": -1}

    def test_unknown_reasoning_effort_is_refused(self) -> None:
        _expect_refusal(
            {"input": "Hi", "reasoning": {"effort": "urgent"}}, status_code=400, code="model_source_invalid_request"
        )

    def test_json_object_format_sets_response_mime_type(self) -> None:
        request = self._generation_config({"text": {"format": {"type": "json_object"}}})
        assert request["responseMimeType"] == "application/json"

    def test_json_schema_format_sets_mime_type_and_schema(self) -> None:
        schema = {"type": "object", "properties": {"answer": {"type": "string"}}}
        request = self._generation_config(
            {"text": {"format": {"type": "json_schema", "name": "answer", "schema": schema}}}
        )
        assert request["responseMimeType"] == "application/json"
        assert request["responseJsonSchema"] == schema

    def test_text_format_emits_nothing_and_unknown_format_is_refused(self) -> None:
        request = self._request({"text": {"format": {"type": "text"}}})
        assert "responseMimeType" not in request.get("generationConfig", {})
        _expect_refusal(
            {"input": "Hi", "text": {"format": {"type": "omega"}}}, status_code=400, code="model_source_invalid_request"
        )

    def test_invalid_option_values_are_refused(self) -> None:
        extras: tuple[dict[str, JsonValue], ...] = (
            {"max_output_tokens": 0},
            {"max_output_tokens": "many"},
            {"temperature": True},
            {"top_p": "high"},
            {"stop": [42]},
        )
        for extra in extras:
            _expect_refusal({"input": "Hi", **extra}, status_code=400, code="model_source_invalid_request")


# -- non-streaming projection -----------------------------------------------------------------


def _wrapped(*candidates: dict[str, JsonValue], **response_extra: JsonValue) -> dict[str, JsonValue]:
    candidate_list: list[JsonValue] = list(candidates)
    return {"response": {"candidates": candidate_list, **response_extra}, "traceId": "trace-1"}


class TestNonStreamingProjection:
    def test_text_thought_and_function_call_project_in_order(self) -> None:
        completion = project_code_assist_completion(
            _wrapped(
                _candidate(
                    {"text": "Hello"},
                    {"thought": True, "text": "thinking"},
                    {"text": " world"},
                    {"functionCall": {"name": "get_weather", "id": "call_5", "args": {"city": "Irkutsk"}}},
                    finish_reason="STOP",
                ),
                usageMetadata=_USAGE_METADATA,
                modelVersion="gemini-2.5-pro-latest",
            ),
            public_model=PUBLIC_MODEL,
            upstream_status_code=200,
        )
        payload = completion.payload
        assert payload["model"] == PUBLIC_MODEL
        assert "gemini-2.5-pro-latest" not in str(payload)
        assert payload["status"] == "completed"
        assert payload["output_text"] == "Hello world"
        items = _items(payload["output"])
        # The thought part splits the assistant text into two message items:
        # each continuous text run is one item, in part order.
        assert [_mapping(item)["type"] for item in items] == [
            "message",
            "reasoning",
            "message",
            "function_call",
        ]
        message = _mapping(items[0])
        reasoning = _mapping(items[1])
        second_message = _mapping(items[2])
        function_call = _mapping(items[3])
        assert message["content"] == [{"type": "output_text", "text": "Hello", "annotations": []}]
        assert reasoning["summary"] == [{"type": "summary_text", "text": "thinking"}]
        assert second_message["content"] == [{"type": "output_text", "text": " world", "annotations": []}]
        assert function_call["call_id"] == "call_5"
        assert function_call["id"] == "fc_call_5"
        assert function_call["name"] == "get_weather"
        assert function_call["arguments"] == '{"city":"Irkutsk"}'
        usage_payload = _mapping(payload["usage"])
        assert usage_payload == {
            "input_tokens": 100,
            "output_tokens": 70,
            "input_tokens_details": {"cached_tokens": 10},
            "output_tokens_details": {"reasoning_tokens": 20},
            "total_tokens": 170,
        }
        assert completion.usage == SourceUsage(
            input_tokens=100, output_tokens=70, cached_input_tokens=10, reasoning_tokens=20
        )
        assert completion.upstream_status_code == 200
        assert completion.timings is None

    def test_total_tokens_fall_back_to_the_component_sum(self) -> None:
        completion = project_code_assist_completion(
            _wrapped(_candidate({"text": "ok"}, finish_reason="STOP"), usageMetadata={"promptTokenCount": 3}),
            public_model=PUBLIC_MODEL,
            upstream_status_code=200,
        )
        payload = completion.payload
        usage_payload = _mapping(payload["usage"])
        assert usage_payload["total_tokens"] == 3
        assert usage_payload["output_tokens"] == 0

    def test_missing_usage_reports_no_usage(self) -> None:
        completion = project_code_assist_completion(
            _wrapped(_candidate({"text": "ok"}, finish_reason="STOP")),
            public_model=PUBLIC_MODEL,
            upstream_status_code=200,
        )
        assert completion.usage is None
        assert "usage" not in completion.payload

    def test_max_tokens_finish_reason_is_incomplete(self) -> None:
        completion = project_code_assist_completion(
            _wrapped(_candidate({"text": "partial"}, finish_reason="MAX_TOKENS")),
            public_model=PUBLIC_MODEL,
            upstream_status_code=200,
        )
        assert completion.payload["status"] == "incomplete"
        assert completion.payload["incomplete_details"] == {"reason": "max_output_tokens"}

    def test_safety_finish_reason_is_content_filter(self) -> None:
        completion = project_code_assist_completion(
            _wrapped(_candidate({"text": ""}, finish_reason="SAFETY")),
            public_model=PUBLIC_MODEL,
            upstream_status_code=200,
        )
        assert completion.payload["status"] == "incomplete"
        assert completion.payload["incomplete_details"] == {"reason": "content_filter"}

    def test_prompt_feedback_block_is_content_filter_with_empty_output(self) -> None:
        completion = project_code_assist_completion(
            _wrapped(promptFeedback={"blockReason": "SAFETY"}),
            public_model=PUBLIC_MODEL,
            upstream_status_code=200,
        )
        assert completion.payload["status"] == "incomplete"
        assert completion.payload["incomplete_details"] == {"reason": "content_filter"}
        assert completion.payload["output"] == []

    def test_malformed_wrapped_frames_are_upstream_errors(self) -> None:
        malformed: list[Any] = [
            {"traceId": "t"},
            {"response": "nope"},
            {"response": {"candidates": "nope"}},
            {"response": {"candidates": ["nope"]}},
            {"response": {}},
            {"response": {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png"}}]}}]}},
            {"response": {"candidates": [{"content": {"parts": [{"functionCall": {}}]}}]}},
            {"response": {"candidates": [{"content": {"parts": "nope"}}]}},
        ]
        for wrapped in malformed:
            with pytest.raises(ModelSourceForwardingError) as excinfo:
                project_code_assist_completion(wrapped, public_model=PUBLIC_MODEL, upstream_status_code=200)
            assert excinfo.value.status_code == 502
            error = _mapping(excinfo.value.payload["error"])
            assert error.get("code") == "invalid_upstream_response"


# -- usage metadata ---------------------------------------------------------------------------


class TestUsageMetadata:
    def test_absent_metadata_reports_no_usage(self) -> None:
        assert usage_from_code_assist_usage_metadata(None) is None
        assert usage_from_code_assist_usage_metadata({"trace": 1}) is None

    def test_counts_map_onto_source_usage(self) -> None:
        usage = usage_from_code_assist_usage_metadata(_USAGE_METADATA)
        assert usage == SourceUsage(input_tokens=100, output_tokens=70, cached_input_tokens=10, reasoning_tokens=20)

    def test_absent_counts_read_as_zero(self) -> None:
        usage = usage_from_code_assist_usage_metadata({"promptTokenCount": 5})
        assert usage == SourceUsage(input_tokens=5, output_tokens=0, cached_input_tokens=0, reasoning_tokens=0)


# -- streaming projection ---------------------------------------------------------------------

_TEXT_FRAME: dict[str, JsonValue] = {"response": {"candidates": [{"content": {"parts": [{"text": "Hel"}]}}]}}
_TEXT_FRAME_2: dict[str, JsonValue] = {
    "response": {
        "candidates": [
            {"content": {"parts": [{"text": "lo"}]}},
            {"content": {"parts": [{"text": "ignored"}]}, "index": 1},
        ]
    }
}
_THOUGHT_FRAME: dict[str, JsonValue] = {
    "response": {"candidates": [{"content": {"parts": [{"thought": True, "text": "hmm"}]}}]}
}
_FUNCTION_FRAME: dict[str, JsonValue] = {
    "response": {
        "candidates": [
            {
                "content": {
                    "parts": [{"functionCall": {"name": "get_weather", "id": "call_7", "args": {"city": "Irkutsk"}}}]
                },
            },
        ]
    }
}
_TERMINAL_FRAME: dict[str, JsonValue] = {
    "response": {
        "candidates": [{"content": {"parts": []}, "finishReason": "STOP"}],
        "usageMetadata": _USAGE_METADATA,
        "modelVersion": "gemini-2.5-pro-latest",
    }
}


class TestStreamingProjection:
    def test_full_stream_event_order_indices_and_ids(self) -> None:
        events = _project([_TEXT_FRAME, _TEXT_FRAME_2, _THOUGHT_FRAME, _FUNCTION_FRAME, _TERMINAL_FRAME])
        assert _types(events) == [
            "response.created",
            "response.output_item.added",
            "response.content_part.added",
            "response.output_text.delta",
            "response.output_text.delta",
            "response.output_text.done",
            "response.content_part.done",
            "response.output_item.done",
            "response.output_item.added",
            "response.reasoning_summary_part.added",
            "response.reasoning_summary_text.delta",
            "response.reasoning_summary_text.done",
            "response.reasoning_summary_part.done",
            "response.output_item.done",
            "response.output_item.added",
            "response.function_call_arguments.delta",
            "response.function_call_arguments.done",
            "response.output_item.done",
            "response.completed",
        ]

        created = events[0]
        created_response = _mapping(created["response"])
        assert created_response["model"] == PUBLIC_MODEL
        assert created_response["status"] == "in_progress"
        response_id = created_response["id"]
        assert isinstance(response_id, str) and response_id.startswith("resp_")

        message_id = ""
        reasoning_id = ""
        for event in events:
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "message":
                assert event["output_index"] == 0
                message_id = str(item["id"])
            if isinstance(item, dict) and item.get("type") == "reasoning":
                assert event["output_index"] == 1
                reasoning_id = str(item["id"])

        # The message item: one id across added / deltas / done, sequential indices.
        deltas = [event for event in events if event["type"] == "response.output_text.delta"]
        assert [event["delta"] for event in deltas] == ["Hel", "lo"]
        for delta in deltas:
            assert delta["item_id"] == message_id
            assert delta["output_index"] == 0
            assert delta["content_index"] == 0
        text_done = events[5]
        assert text_done["text"] == "Hello"
        assert text_done["item_id"] == message_id

        # The reasoning item: one id across its events, summary_index 0.
        reasoning_delta = events[10]
        assert reasoning_delta["delta"] == "hmm"
        assert reasoning_delta["item_id"] == reasoning_id
        assert reasoning_delta["summary_index"] == 0
        reasoning_done = events[13]
        reasoning_item = _mapping(reasoning_done["item"])
        assert reasoning_item["summary"] == [{"type": "summary_text", "text": "hmm"}]
        assert reasoning_item["id"] == reasoning_id

        # The function call: the upstream id is preserved as call_id.
        fc_added = events[14]
        fc_item = _mapping(fc_added["item"])
        assert fc_item["call_id"] == "call_7"
        assert fc_item["id"] == "fc_call_7"
        assert fc_item["name"] == "get_weather"
        assert fc_added["output_index"] == 2
        args_delta = events[15]
        assert args_delta["item_id"] == fc_item["id"]
        assert args_delta["output_index"] == 2
        assert args_delta["delta"] == '{"city":"Irkutsk"}'
        args_done = events[16]
        assert args_done["arguments"] == '{"city":"Irkutsk"}'
        fc_done = events[17]
        assert fc_done["item"] == dict(fc_item) | {"status": "completed", "arguments": '{"city":"Irkutsk"}'}

        # The terminal carries the cumulative usage and the public model.
        completed = events[-1]
        assert completed["type"] == "response.completed"
        response = _mapping(completed["response"])
        assert response["id"] == response_id
        assert response["model"] == PUBLIC_MODEL
        assert response["status"] == "completed"
        assert response["usage"] == {
            "input_tokens": 100,
            "output_tokens": 70,
            "input_tokens_details": {"cached_tokens": 10},
            "output_tokens_details": {"reasoning_tokens": 20},
            "total_tokens": 170,
        }
        output_items = _items(response["output"])
        assert [_mapping(item)["type"] for item in output_items] == [
            "message",
            "reasoning",
            "function_call",
        ]

    def test_usage_only_frames_update_the_snapshot(self) -> None:
        projector = GeminiResponsesStreamProjector(public_model=PUBLIC_MODEL, created_at=1700000000)
        assert projector.feed({"response": {"candidates": [{"content": {"parts": [{"text": "a"}]}}]}}) != []
        projector.feed({"response": {"usageMetadata": {"promptTokenCount": 1}}})
        assert projector.usage == SourceUsage(
            input_tokens=1, output_tokens=0, cached_input_tokens=0, reasoning_tokens=0
        )
        events = _events(projector.feed(_TERMINAL_FRAME))
        events.extend(_events(projector.finish()))
        completed = events[-1]
        response = _mapping(completed["response"])
        usage_payload = _mapping(response["usage"])
        assert usage_payload["input_tokens"] == 100

    def test_empty_args_function_call_emits_no_delta(self) -> None:
        frame: dict[str, JsonValue] = {
            "response": {"candidates": [{"content": {"parts": [{"functionCall": {"name": "ping"}}]}}]}
        }
        events = _project([frame, _TERMINAL_FRAME])
        types = _types(events)
        assert "response.function_call_arguments.delta" not in types
        done = next(event for event in events if event["type"] == "response.function_call_arguments.done")
        assert done["arguments"] == "{}"
        item_done = next(
            event
            for event in events
            if event["type"] == "response.output_item.done" and isinstance(event.get("item"), dict)
        )
        item = _mapping(item_done["item"])
        assert str(item["call_id"]).startswith("call_")

    def test_incomplete_and_blocked_terminals(self) -> None:
        events = _project(
            [
                {
                    "response": {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [{"text": "cut"}],
                                },
                                "finishReason": "MAX_TOKENS",
                            }
                        ]
                    }
                },
            ]
        )
        assert events[-1]["type"] == "response.incomplete"
        response = _mapping(events[-1]["response"])
        assert response["incomplete_details"] == {"reason": "max_output_tokens"}

        events = _project([{"response": {"promptFeedback": {"blockReason": "SAFETY"}}}])
        assert events[-1]["type"] == "response.incomplete"
        response = _mapping(events[-1]["response"])
        assert response["incomplete_details"] == {"reason": "content_filter"}
        assert response["output"] == []

    def test_truncated_stream_without_terminal_is_not_a_success(self) -> None:
        projector = GeminiResponsesStreamProjector(public_model=PUBLIC_MODEL)
        projector.feed(_TEXT_FRAME)
        with pytest.raises(ModelSourceForwardingError) as excinfo:
            projector.finish()
        assert excinfo.value.status_code == 502
        error = _mapping(excinfo.value.payload["error"])
        assert error.get("code") == "invalid_upstream_response"

    def test_stream_without_any_response_frame_yields_nothing(self) -> None:
        projector = GeminiResponsesStreamProjector(public_model=PUBLIC_MODEL)
        assert projector.feed({"traceId": "keepalive"}) == []
        assert projector.finish() == []

    def test_malformed_frames_are_upstream_errors(self) -> None:
        projector = GeminiResponsesStreamProjector(public_model=PUBLIC_MODEL)
        with pytest.raises(ModelSourceForwardingError):
            projector.feed(cast(Any, "not-a-mapping"))
        malformed_frames: tuple[dict[str, JsonValue], ...] = (
            {"response": {"candidates": "nope"}},
            {"response": {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png"}}]}}]}},
        )
        for wrapped in malformed_frames:
            with pytest.raises(ModelSourceForwardingError) as excinfo:
                GeminiResponsesStreamProjector(public_model=PUBLIC_MODEL).feed(wrapped)
            assert excinfo.value.status_code == 502

    def test_finish_is_idempotent_after_a_terminal(self) -> None:
        projector = GeminiResponsesStreamProjector(public_model=PUBLIC_MODEL)
        projector.feed(_TERMINAL_FRAME)
        first = projector.finish()
        assert len(first) == 1
        assert projector.finish() == []

    def test_fixed_created_at_and_response_id_are_stable(self) -> None:
        projector = GeminiResponsesStreamProjector(public_model=PUBLIC_MODEL, response_id="resp_fixed", created_at=7)
        events = _events(projector.feed(_TEXT_FRAME))
        created = events[0]
        response = _mapping(created["response"])
        assert response["id"] == "resp_fixed"
        assert response["created_at"] == 7
