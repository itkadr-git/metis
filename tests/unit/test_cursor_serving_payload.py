import json

import pytest

from app.core.clients.cursor_agent_v1.wire import encode_run_request
from app.core.openai.exceptions import ClientPayloadError
from app.core.types import JsonValue
from app.modules.model_sources.cursor import prepare_cursor_run


def test_simple_input_and_declared_tools() -> None:
    prepared = prepare_cursor_run(
        {
            "input": "hello",
            "instructions": "system",
            "parallel_tool_calls": False,
            "tools": [
                {
                    "type": "function",
                    "name": "lookup",
                    "description": "Find a value",
                    "parameters": {"type": "object", "properties": {"key": {"type": "string"}}},
                }
            ],
        },
        upstream_model="upstream",
        conversation_id="conversation",
    )
    assert prepared.max_pending_calls == 1
    request = prepared.request
    assert request.user_text == "hello"
    assert request.system_text == "system"
    assert request.history_messages == ()
    assert request.tools[0].name == "lookup"
    assert json.loads(request.tools[0].input_schema_json)["properties"]["key"]["type"] == "string"


def test_dialogue_uses_latest_user_as_action_without_duplication() -> None:
    prepared = prepare_cursor_run(
        {
            "input": [
                {"role": "user", "content": "first"},
                {"role": "assistant", "content": [{"type": "output_text", "text": "answer"}]},
                {"role": "user", "content": [{"type": "input_text", "text": "second"}]},
            ]
        },
        upstream_model="upstream",
        conversation_id="conversation",
    )
    assert prepared.request.user_text == "second"
    documents = [json.loads(message) for message in prepared.request.history_messages]
    assert [document["role"] for document in documents] == ["user", "assistant"]
    assert sum(document["content"][0]["text"] == "second" for document in documents) == 0


def test_unique_tool_result_precedes_next_run_action() -> None:
    prepared = prepare_cursor_run(
        {
            "input": [
                {"role": "user", "content": "run the lookup"},
                {
                    "type": "function_call",
                    "call_id": "call-1",
                    "name": "lookup",
                    "arguments": '{"key":"value"}',
                },
                {"type": "function_call_output", "call_id": "call-1", "output": "unique-result-marker"},
                {"role": "user", "content": "use the result"},
            ]
        },
        upstream_model="upstream",
        conversation_id="conversation",
    )
    assert prepared.request.user_text == "use the result"
    documents = [json.loads(message) for message in prepared.request.history_messages]
    assert documents[1]["content"][0]["type"] == "tool-call"
    assert documents[1]["content"][0]["args"] == {"key": "value"}
    assert documents[2]["role"] == "tool"
    assert documents[2]["content"][0]["result"] == "unique-result-marker"
    assert documents[2]["content"][0]["toolName"] == "lookup"
    encode_run_request(prepared.request)
    assert any(b"unique-result-marker" in blob for blob in prepared.request.blob_store.values())
    assert any(b"use the result" in blob for blob in prepared.request.blob_store.values()) is False


def test_tool_image_is_validated_and_lifted_by_wire_history() -> None:
    prepared = prepare_cursor_run(
        {
            "input": [
                {"role": "user", "content": "inspect"},
                {"type": "function_call", "call_id": "call-1", "name": "camera", "arguments": "{}"},
                {
                    "type": "function_call_output",
                    "call_id": "call-1",
                    "output": [
                        {"type": "output_text", "text": "photo"},
                        {"type": "input_image", "image_url": "data:image/png;base64,cG5n"},
                    ],
                },
            ]
        },
        upstream_model="upstream",
        conversation_id="conversation",
    )
    encode_run_request(prepared.request)
    documents = [json.loads(blob) for blob in prepared.request.blob_store.values()]
    assert documents[-1]["role"] == "user"
    assert documents[-1]["content"][1] == {"type": "image", "image": "cG5n", "mimeType": "image/png"}


def test_tool_choice_none_disables_declarations() -> None:
    prepared = prepare_cursor_run(
        {"input": "hello", "tool_choice": "none", "tools": [{"type": "function", "name": "lookup"}]},
        upstream_model="upstream",
        conversation_id="conversation",
    )
    assert prepared.request.tools == ()


@pytest.mark.parametrize(
    "payload",
    [
        {"input": "hello", "previous_response_id": "resp_previous"},
        {"input": "hello", "tool_choice": "required"},
        {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": "data:image/png;base64,cG5n"}]}]},
        {"input": [{"type": "function_call_output", "call_id": "foreign", "output": "result"}]},
        {"input": []},
    ],
)
def test_unsupported_or_invalid_input_fails_before_run(payload: dict) -> None:
    with pytest.raises(ClientPayloadError):
        prepare_cursor_run(payload, upstream_model="upstream", conversation_id="conversation")


def test_same_text_from_two_conversations_keeps_distinct_run_identity() -> None:
    first = prepare_cursor_run({"input": "same"}, upstream_model="upstream", conversation_id="first")
    second = prepare_cursor_run({"input": "same"}, upstream_model="upstream", conversation_id="second")
    assert first.request.user_text == second.request.user_text
    assert first.request.conversation_id != second.request.conversation_id


def test_reasoning_output_roundtrips_as_structured_assistant_history() -> None:
    reasoning_output: list[JsonValue] = [
        {
            "id": "rs_1",
            "type": "reasoning",
            "status": "completed",
            "summary": [],
            "content": [{"type": "reasoning_text", "text": "analysis"}],
        },
        {
            "id": "msg_1",
            "type": "message",
            "status": "completed",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "answer", "annotations": []}],
        },
    ]
    prepared = prepare_cursor_run(
        {
            "input": [
                {"role": "user", "content": "first"},
                *reasoning_output,
                {"role": "user", "content": "second"},
            ]
        },
        upstream_model="upstream",
        conversation_id="conversation",
    )
    documents = [json.loads(message) for message in prepared.request.history_messages]
    assert documents[1] == {"role": "assistant", "content": [{"type": "reasoning", "text": "analysis"}]}
    assert documents[2]["content"][0]["text"] == "answer"
    assert prepared.request.user_text == "second"


def test_tool_choice_none_still_rejects_unsupported_tool_types() -> None:
    with pytest.raises(ClientPayloadError, match="only declared function tools"):
        prepare_cursor_run(
            {"input": "hello", "tool_choice": "none", "tools": [{"type": "web_search"}]},
            upstream_model="upstream",
            conversation_id="conversation",
        )


@pytest.mark.parametrize(
    "payload",
    [
        {"input": "hello", "text": {"format": {"type": "json_object"}}},
        {"input": "hello", "tools": [{"type": "function", "name": "lookup", "strict": True}]},
        {"input": "bad \ud800"},
        {"input": "hello", "instructions": "bad \ud800"},
        {"input": "hello", "tools": [{"type": "function", "name": "lookup", "parameters": {"title": "\ud800"}}]},
    ],
)
def test_parameters_and_invalid_unicode_fail_before_run(payload: dict) -> None:
    with pytest.raises(ClientPayloadError):
        prepare_cursor_run(payload, upstream_model="upstream", conversation_id="conversation")


def test_runner_blob_bound_is_checked_during_prepare() -> None:
    items: list[JsonValue] = []
    for index in range(4097):
        role = "user" if index % 2 == 0 else "assistant"
        items.append({"role": role, "content": f"unique-{index}"})
    items.append({"role": "user", "content": "latest"})
    with pytest.raises(ClientPayloadError, match="blob-store limits"):
        prepare_cursor_run({"input": items}, upstream_model="upstream", conversation_id="conversation")


def test_request_context_limit_is_checked_during_prepare() -> None:
    with pytest.raises(ClientPayloadError, match="wire limits"):
        prepare_cursor_run(
            {"input": "hello", "instructions": "x" * (16 * 1024 * 1024)},
            upstream_model="upstream",
            conversation_id="conversation",
        )
    with pytest.raises(ClientPayloadError, match="wire limits"):
        prepare_cursor_run(
            {"input": "hello", "instructions": "x" * (16 * 1024 * 1024 - 65)},
            upstream_model="upstream",
            conversation_id="conversation",
        )


def test_summary_only_reasoning_roundtrips() -> None:
    prepared = prepare_cursor_run(
        {
            "input": [
                {"role": "user", "content": "first"},
                {"type": "reasoning", "summary": [{"type": "summary_text", "text": "summary"}]},
                {"role": "user", "content": "second"},
            ]
        },
        upstream_model="upstream",
        conversation_id="conversation",
    )
    documents = [json.loads(message) for message in prepared.request.history_messages]
    assert documents[1] == {"role": "assistant", "content": [{"type": "reasoning", "text": "summary"}]}
