import hashlib
import json

import pytest

from app.core.clients.cursor_agent_v1.wire import (
    CursorMedia,
    CursorRunRequest,
    CursorToolDefinition,
    CursorToolResult,
    CursorWireError,
    decode_proto_fields,
    encode_heartbeat,
    encode_kv_get_result,
    encode_kv_set_result,
    encode_mcp_result,
    encode_request_context_result,
    encode_run_request,
)


def _decode_proto_fields(data: int | bytes) -> list[tuple[int, int, int | bytes]]:
    assert isinstance(data, bytes)
    return decode_proto_fields(data)


def _fields(data: int | bytes) -> dict[int, int | bytes]:
    return {number: value for number, _, value in _decode_proto_fields(data)}


def test_run_request_golden_without_history() -> None:
    payload = encode_run_request(CursorRunRequest(model="m", conversation_id="c", user_text="u", message_id="id"))
    assert payload.hex() == "0a220a00120b0a090a070a0175120269641a090a016d1a016d22016d2a01634a030a016d"


def test_run_request_hashes_and_deduplicates_history() -> None:
    first = b'{"role":"user","content":"first"}'
    second = b'{"role":"assistant","content":"second"}'
    request = CursorRunRequest(
        model="m",
        conversation_id="c",
        user_text="third",
        history_messages=(first, second, first),
    )
    payload = encode_run_request(request)
    first_hash = hashlib.sha256(first).digest()
    second_hash = hashlib.sha256(second).digest()

    outer = _decode_proto_fields(payload)
    agent = _fields(outer[0][2])
    state_fields = _decode_proto_fields(agent[1])
    assert [value for number, _, value in state_fields if number == 1] == [first_hash, second_hash, first_hash]
    assert request.blob_store == {first_hash.hex(): first, second_hash.hex(): second}
    action = _fields(agent[2])
    user_action = _fields(action[1])
    user_message = _fields(user_action[1])
    assert user_message[1] == b"third"


def test_resume_uses_checkpoint_and_resume_action() -> None:
    payload = encode_run_request(
        CursorRunRequest(model="m", conversation_id="c", checkpoint=b"checkpoint", resume=True)
    )
    agent = _fields(_decode_proto_fields(payload)[0][2])
    assert agent[1] == b"checkpoint"
    action = _fields(agent[2])
    assert _fields(action[2]) == {}


def test_tools_and_request_context_carry_schema_and_instructions() -> None:
    tool = CursorToolDefinition(
        name="lookup",
        description="Lookup value",
        input_schema_json='{"type":"object","properties":{"key":{"type":"string"}}}',
    )
    request = CursorRunRequest(
        model="m",
        conversation_id="c",
        user_text="u",
        tools=(tool,),
        system_text="system instructions",
    )
    run = encode_run_request(request)
    agent = _fields(_decode_proto_fields(run)[0][2])
    tools = _fields(agent[4])
    definition = _fields(tools[1])
    assert definition[1] == b"lookup"
    assert definition[6] == tool.input_schema_json.encode()

    encoded = encode_request_context_result(request, numeric_id=7, exec_id="exec-1")
    outer = _fields(encoded)
    exec_message = _fields(outer[2])
    assert exec_message[1] == 7
    result = _fields(exec_message[10])
    success = _fields(result[1])
    context = _fields(success[1])
    assert context[16] == b"system instructions"
    assert _fields(context[7])[6] == tool.input_schema_json.encode()


def test_mcp_result_carries_text_and_images() -> None:
    result = CursorToolResult(
        tool_call_id="call-1",
        content="answer",
        is_error=True,
        media=(CursorMedia(data=b"png", mime_type="image/png"),),
    )
    encoded = encode_mcp_result(9, "exec-9", result)
    outer = _fields(encoded)
    exec_message = _fields(outer[2])
    assert exec_message[1] == 9
    result_message = _fields(exec_message[11])
    success_fields = _decode_proto_fields(result_message[1])
    text_item = _fields(success_fields[0][2])
    assert _fields(text_item[1])[1] == b"answer"
    image_item = _fields(success_fields[1][2])
    image = _fields(image_item[2])
    assert image[1] == b"png"
    assert image[2] == b"image/png"
    assert success_fields[2] == (2, 0, 1)


def test_heartbeat_and_kv_helpers() -> None:
    assert _decode_proto_fields(encode_heartbeat()) == [(7, 2, b"")]
    get = _fields(_fields(encode_kv_get_result(4, b"blob"))[3])
    assert get[1] == 4
    result = _fields(get[2])
    assert result[1] == b"blob"
    set_result = _fields(_fields(encode_kv_set_result(5))[3])
    assert set_result[1] == 5
    assert _fields(set_result[3]) == {}


def test_invalid_inputs_fail_closed() -> None:
    with pytest.raises(CursorWireError, match="requires model"):
        encode_run_request(CursorRunRequest(model="", conversation_id="c", user_text="u"))
    with pytest.raises(CursorWireError, match="invalid JSON"):
        encode_run_request(
            CursorRunRequest(model="m", conversation_id="c", history_messages=(b"not-json",), user_text="u")
        )
    with pytest.raises(CursorWireError, match="invalid JSON"):
        encode_run_request(
            CursorRunRequest(
                model="m",
                conversation_id="c",
                user_text="u",
                tools=(CursorToolDefinition("tool", "description", "not-json"),),
            )
        )
    with pytest.raises(CursorWireError, match="must be a JSON object"):
        encode_run_request(
            CursorRunRequest(
                model="m",
                conversation_id="c",
                user_text="u",
                tools=(CursorToolDefinition("tool", "description", "1"),),
            )
        )


def test_proto_decoder_rejects_truncated_and_overflowing_varints() -> None:
    with pytest.raises(CursorWireError, match="truncated"):
        _decode_proto_fields(b"\x80")
    with pytest.raises(CursorWireError, match="overflows"):
        _decode_proto_fields(b"\xff" * 10)
    with pytest.raises(CursorWireError, match="unsupported"):
        _decode_proto_fields(b"\x0b\x00")


def test_tool_result_media_is_lifted_into_user_history() -> None:
    tool_message = (
        b'{"role":"tool","content":[{"type":"tool-result","toolCallId":"call-1","toolName":"camera",'
        b'"result":"photo","experimental_content":[{"type":"image","image":"cG5n","mimeType":"image/png"}]}]}'
    )
    request = CursorRunRequest(model="m", conversation_id="c", user_text="continue", history_messages=(tool_message,))
    encode_run_request(request)
    assert len(request.blob_store) == 2
    documents = [json.loads(message) for message in request.blob_store.values()]
    assert documents[0]["role"] == "tool"
    assert "experimental_content" not in documents[0]["content"][0]
    assert documents[1]["role"] == "user"
    assert documents[1]["content"][1]["image"] == "cG5n"


def test_history_requires_utf8_json() -> None:
    raw = '{"role":"user","content":"text"}'.encode("utf-16")
    with pytest.raises(CursorWireError, match="invalid JSON"):
        encode_run_request(CursorRunRequest(model="m", conversation_id="c", user_text="u", history_messages=(raw,)))


def test_proto_decoder_caps_field_count() -> None:
    with pytest.raises(CursorWireError, match="too many fields"):
        _decode_proto_fields(b"\x08\x00" * 100_001)


def test_tool_image_without_mime_defaults_to_png() -> None:
    raw = (
        b'{"role":"tool","content":[{"type":"tool-result","toolCallId":"call-1","toolName":"camera",'
        b'"result":"photo","experimental_content":[{"type":"image","image":"cG5n"}]}]}'
    )
    request = CursorRunRequest(model="m", conversation_id="c", user_text="u", history_messages=(raw,))
    encode_run_request(request)
    documents = [json.loads(message) for message in request.blob_store.values()]
    assert documents[1]["content"][1]["mimeType"] == "image/png"


def test_json_serializer_replaces_lone_surrogates() -> None:
    raw = b'{"role":"tool","content":[{"type":"tool-result","result":"\\ud800"}]}'
    request = CursorRunRequest(model="m", conversation_id="c", user_text="u", history_messages=(raw,))
    encode_run_request(request)
    assert "\ufffd".encode() in next(iter(request.blob_store.values()))


def test_many_repeated_history_roots_do_not_reencode_state() -> None:
    raw = b'{"role":"user","content":"same"}'
    request = CursorRunRequest(
        model="m",
        conversation_id="c",
        user_text="continue",
        history_messages=(raw,) * 10_000,
    )
    payload = encode_run_request(request)
    assert len(request.blob_store) == 1
    assert len(payload) > 100_000


def test_json_serializer_preserves_non_bmp_text() -> None:
    raw = b'{"role":"tool","content":[{"type":"tool-result","result":"\xf0\x9f\x98\x80"}]}'
    request = CursorRunRequest(model="m", conversation_id="c", user_text="u", history_messages=(raw,))
    encode_run_request(request)
    assert "😀".encode() in next(iter(request.blob_store.values()))


def test_mcp_result_rejects_total_oversize_before_completion() -> None:
    result = CursorToolResult(
        tool_call_id="call-1",
        content="",
        media=(
            CursorMedia(data=b"x" * (8 * 1024 * 1024), mime_type="image/png"),
            CursorMedia(data=b"y" * (8 * 1024 * 1024 + 1), mime_type="image/png"),
        ),
    )
    with pytest.raises(CursorWireError, match="16 MiB"):
        encode_mcp_result(1, "exec-1", result)


def test_field_limit_includes_protobuf_header() -> None:
    with pytest.raises(CursorWireError, match="16 MiB"):
        encode_kv_get_result(1, b"x" * (16 * 1024 * 1024 - 12))


def test_history_blob_must_fit_kvget_response() -> None:
    raw = b'{"role":"user","content":"' + b"x" * (16 * 1024 * 1024 - 44) + b'"}'
    request = CursorRunRequest(model="m", conversation_id="c", user_text="u", history_messages=(raw,))
    with pytest.raises(CursorWireError, match="KVGet response limit"):
        encode_run_request(request)
    assert not request.blob_store
