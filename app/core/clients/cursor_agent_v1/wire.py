"""Limited protobuf wire codec for Cursor Agent v1.

Adapted from enderzcx/cursor-agent2api revision
50b6a160fbc7bdb94330c3fc2b85292e9bd87616 (MIT); see app/third_party/cursor_agent_v1.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Final

_CURSOR_MAX_PAYLOAD_BYTES: Final = 16 * 1024 * 1024
_CURSOR_MAX_PROTO_FIELDS: Final = 100_000
CURSOR_MAX_EXEC_ID_BYTES: Final = 1024
_SURROGATE_REPLACEMENTS: Final = {codepoint: 0xFFFD for codepoint in range(0xD800, 0xE000)}
_AGENT_CLIENT_RUN_REQUEST: Final = 1
_AGENT_CLIENT_EXEC_MESSAGE: Final = 2
_AGENT_CLIENT_KV_MESSAGE: Final = 3
_AGENT_CLIENT_HEARTBEAT: Final = 7
_WIRE_VARINT: Final = 0
_WIRE_FIXED64: Final = 1
_WIRE_BYTES: Final = 2
_WIRE_FIXED32: Final = 5


class CursorWireError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class CursorToolDefinition:
    name: str
    description: str
    input_schema_json: str


@dataclass(frozen=True, slots=True)
class CursorMedia:
    data: bytes
    mime_type: str


@dataclass(frozen=True, slots=True)
class CursorToolResult:
    tool_call_id: str
    content: str
    is_error: bool = False
    media: tuple[CursorMedia, ...] = ()


@dataclass(frozen=True, slots=True)
class CursorRunRequest:
    model: str
    conversation_id: str
    user_text: str = ""
    message_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    history_messages: tuple[bytes, ...] = ()
    checkpoint: bytes = b""
    tools: tuple[CursorToolDefinition, ...] = ()
    system_text: str = ""
    resume: bool = False
    blob_store: dict[str, bytes] = field(default_factory=dict)


def _append_varint(dst: bytearray, value: int) -> None:
    if value < 0:
        raise CursorWireError("negative protobuf varint")
    while value >= 0x80:
        dst.append((value & 0x7F) | 0x80)
        value >>= 7
    dst.append(value)


def _append_tag(dst: bytearray, number: int, wire_type: int) -> None:
    _append_varint(dst, (number << 3) | wire_type)


def _append_bytes_field(dst: bytearray, number: int, value: bytes | bytearray) -> bytes:
    _extend_bytes_field(dst, number, value)
    return bytes(dst)


def _extend_bytes_field(dst: bytearray, number: int, value: bytes | bytearray) -> None:
    header_size = _varint_size((number << 3) | _WIRE_BYTES) + _varint_size(len(value))
    if len(value) > _CURSOR_MAX_PAYLOAD_BYTES or len(dst) + header_size + len(value) > _CURSOR_MAX_PAYLOAD_BYTES:
        raise CursorWireError("Cursor Agent v1 field exceeds the 16 MiB limit")
    _append_tag(dst, number, _WIRE_BYTES)
    _append_varint(dst, len(value))
    dst.extend(value)


def _varint_size(value: int) -> int:
    size = 1
    while value >= 0x80:
        value >>= 7
        size += 1
    return size


def _append_string_field(dst: bytearray, number: int, value: str) -> bytes:
    if value:
        _append_bytes_field(dst, number, value.encode("utf-8"))
    return bytes(dst)


def _append_varint_field(dst: bytearray, number: int, value: int) -> bytes:
    _append_tag(dst, number, _WIRE_VARINT)
    _append_varint(dst, value)
    return bytes(dst)


def encode_heartbeat() -> bytes:
    return _append_bytes_field(bytearray(), _AGENT_CLIENT_HEARTBEAT, b"")


def encode_run_request(request: CursorRunRequest) -> bytes:
    if not request.model or not request.conversation_id or (not request.resume and not request.user_text):
        raise CursorWireError("Cursor Agent v1 run requires model, conversation id, and a user or resume action")
    conversation_state = bytearray(request.checkpoint)
    if not conversation_state:
        history = _lift_tool_result_media(request.history_messages)
        for index, message in enumerate(history):
            _strict_json_object(message, context=f"history message {index}")
            _validate_kv_blob_size(message)
            root_id = hashlib.sha256(message).digest()
            request.blob_store[root_id.hex()] = bytes(message)
            _extend_bytes_field(conversation_state, 1, root_id)

    action = bytearray()
    if request.resume:
        _append_bytes_field(action, 2, b"")
    else:
        user_message = bytearray()
        _append_string_field(user_message, 1, request.user_text)
        _append_string_field(user_message, 2, str(request.message_id))
        _append_bytes_field(action, 1, bytes(user_message))
        action = bytearray(_append_bytes_field(bytearray(), 1, bytes(action)))

    model_details = bytearray()
    _append_string_field(model_details, 1, request.model)
    _append_string_field(model_details, 3, request.model)
    _append_string_field(model_details, 4, request.model)
    requested_model = bytearray()
    _append_string_field(requested_model, 1, request.model)

    agent_run = bytearray()
    _append_bytes_field(agent_run, 1, bytes(conversation_state))
    _append_bytes_field(agent_run, 2, bytes(action))
    _append_bytes_field(agent_run, 3, bytes(model_details))
    if request.tools:
        _append_bytes_field(agent_run, 4, _encode_tools(request.tools))
    _append_string_field(agent_run, 5, request.conversation_id)
    _append_bytes_field(agent_run, 9, bytes(requested_model))
    return _append_bytes_field(bytearray(), _AGENT_CLIENT_RUN_REQUEST, bytes(agent_run))


def _encode_tool(tool: CursorToolDefinition) -> bytes:
    if not tool.name:
        raise CursorWireError("Cursor tool name is required")
    _strict_json_object(tool.input_schema_json.encode("utf-8"), context=f"tool {tool.name} schema")
    definition = bytearray()
    _append_string_field(definition, 1, tool.name)
    _append_string_field(definition, 2, tool.description)
    _append_string_field(definition, 4, "metis")
    _append_string_field(definition, 5, tool.name)
    _append_string_field(definition, 6, tool.input_schema_json)
    return bytes(definition)


def _encode_tools(tools: tuple[CursorToolDefinition, ...]) -> bytes:
    payload = bytearray()
    for tool in tools:
        _extend_bytes_field(payload, 1, _encode_tool(tool))
    return bytes(payload)


def encode_request_context_result(request: CursorRunRequest, *, numeric_id: int, exec_id: str) -> bytes:
    environment = bytearray()
    _append_string_field(environment, 1, "linux")
    context = bytearray()
    _append_bytes_field(context, 4, bytes(environment))
    for tool in request.tools:
        _extend_bytes_field(context, 7, _encode_tool(tool))
    _append_string_field(context, 16, request.system_text)
    success = _append_bytes_field(bytearray(), 1, bytes(context))
    result = _append_bytes_field(bytearray(), 1, success)
    message = bytearray()
    _append_varint_field(message, 1, numeric_id)
    _append_bytes_field(message, 10, result)
    _append_string_field(message, 15, exec_id)
    return _append_bytes_field(bytearray(), _AGENT_CLIENT_EXEC_MESSAGE, bytes(message))


def encode_kv_get_result(numeric_id: int, blob: bytes | None) -> bytes:
    result = bytearray()
    if blob is not None:
        _append_bytes_field(result, 1, blob)
    message = bytearray()
    _append_varint_field(message, 1, numeric_id)
    _append_bytes_field(message, 2, bytes(result))
    return _append_bytes_field(bytearray(), _AGENT_CLIENT_KV_MESSAGE, bytes(message))


def encode_kv_set_result(numeric_id: int) -> bytes:
    message = bytearray()
    _append_varint_field(message, 1, numeric_id)
    _append_bytes_field(message, 3, b"")
    return _append_bytes_field(bytearray(), _AGENT_CLIENT_KV_MESSAGE, bytes(message))


def encode_mcp_result(numeric_id: int, exec_id: str, result: CursorToolResult) -> bytes:
    if not result.tool_call_id:
        raise CursorWireError("Cursor tool result requires tool_call_id")
    success = bytearray()
    if result.content or not result.media:
        text = _append_string_field(bytearray(), 1, result.content)
        _extend_bytes_field(success, 1, _append_bytes_field(bytearray(), 1, text))
    for media in result.media:
        if not media.data or not media.mime_type.startswith("image/"):
            raise CursorWireError("Cursor tool result media must be a nonempty image")
        image = bytearray()
        _append_bytes_field(image, 1, media.data)
        _append_string_field(image, 2, media.mime_type)
        _extend_bytes_field(success, 1, _append_bytes_field(bytearray(), 2, bytes(image)))
    if result.is_error:
        _append_varint_field(success, 2, 1)
    mcp_result = _append_bytes_field(bytearray(), 1, bytes(success))
    message = bytearray()
    _append_varint_field(message, 1, numeric_id)
    _append_bytes_field(message, 11, mcp_result)
    _append_string_field(message, 15, exec_id)
    return _append_bytes_field(bytearray(), _AGENT_CLIENT_EXEC_MESSAGE, bytes(message))


def _bytes_field_size(number: int, payload_size: int) -> int:
    return _varint_size((number << 3) | _WIRE_BYTES) + _varint_size(payload_size) + payload_size


def _validate_kv_blob_size(blob: bytes) -> None:
    result_size = _bytes_field_size(1, len(blob))
    message_size = 1 + _varint_size(0xFFFFFFFF) + _bytes_field_size(2, result_size)
    if _bytes_field_size(3, message_size) > _CURSOR_MAX_PAYLOAD_BYTES:
        raise CursorWireError("Cursor history blob exceeds the KVGet response limit")


def _strict_json_object(raw: bytes, *, context: str) -> dict[str, object]:
    if not raw or len(raw) > _CURSOR_MAX_PAYLOAD_BYTES:
        raise CursorWireError(f"Cursor {context} is empty or oversized")
    try:
        value = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise CursorWireError(f"Cursor {context} is invalid JSON") from None
    if not isinstance(value, dict):
        raise CursorWireError(f"Cursor {context} must be a JSON object")
    return value


def _lift_tool_result_media(messages: tuple[bytes, ...]) -> Iterator[bytes]:
    for raw in messages:
        document = _strict_json_object(raw, context="history message")
        if document.get("role") != "tool":
            yield raw
            continue
        parts = document.get("content")
        if not isinstance(parts, list):
            yield raw
            continue
        rewritten: list[object] = []
        media: list[object] = []
        for part in parts:
            if not isinstance(part, dict) or not isinstance(part.get("experimental_content"), list):
                rewritten.append(part)
                continue
            rewritten.append({key: value for key, value in part.items() if key != "experimental_content"})
            for content in part["experimental_content"]:
                if not isinstance(content, dict):
                    continue
                kind = content.get("type")
                if kind == "image" and content.get("image"):
                    content = {**content, "mimeType": content.get("mimeType") or "image/png"}
                    if not media:
                        media.append(
                            {
                                "type": "text",
                                "text": "Attachment returned by tool "
                                + str(part.get("toolName") or "")
                                + " (call "
                                + str(part.get("toolCallId") or "")
                                + "):",
                            }
                        )
                    media.append(content)
                elif kind == "file" and content.get("data") and content.get("mimeType"):
                    if not media:
                        media.append(
                            {
                                "type": "text",
                                "text": "Attachment returned by tool "
                                + str(part.get("toolName") or "")
                                + " (call "
                                + str(part.get("toolCallId") or "")
                                + "):",
                            }
                        )
                    media.append(content)
        document["content"] = rewritten
        yield _json_bytes(document)
        if media:
            yield _json_bytes({"role": "user", "content": media})


def _json_bytes(value: object) -> bytes:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return text.translate(_SURROGATE_REPLACEMENTS).encode("utf-8")


def _reject_json_constant(_value: str) -> None:
    raise ValueError("non-finite JSON number")


def decode_proto_fields(data: bytes) -> list[tuple[int, int, int | bytes]]:
    if len(data) > _CURSOR_MAX_PAYLOAD_BYTES:
        raise CursorWireError("Cursor Agent v1 protobuf payload exceeds the 16 MiB limit")
    fields: list[tuple[int, int, int | bytes]] = []
    offset = 0
    while offset < len(data):
        if len(fields) >= _CURSOR_MAX_PROTO_FIELDS:
            raise CursorWireError("Cursor Agent v1 protobuf has too many fields")
        key, offset = _consume_varint(data, offset)
        number, wire_type = key >> 3, key & 7
        if number == 0:
            raise CursorWireError("Cursor Agent v1 protobuf field number is zero")
        if wire_type == _WIRE_VARINT:
            value, offset = _consume_varint(data, offset)
            fields.append((number, wire_type, value))
        elif wire_type == _WIRE_BYTES:
            length, offset = _consume_varint(data, offset)
            if length > _CURSOR_MAX_PAYLOAD_BYTES or offset + length > len(data):
                raise CursorWireError("Cursor Agent v1 protobuf bytes field is truncated or oversized")
            fields.append((number, wire_type, data[offset : offset + length]))
            offset += length
        elif wire_type == _WIRE_FIXED64:
            if offset + 8 > len(data):
                raise CursorWireError("Cursor Agent v1 fixed64 field is truncated")
            fields.append((number, wire_type, data[offset : offset + 8]))
            offset += 8
        elif wire_type == _WIRE_FIXED32:
            if offset + 4 > len(data):
                raise CursorWireError("Cursor Agent v1 fixed32 field is truncated")
            fields.append((number, wire_type, data[offset : offset + 4]))
            offset += 4
        else:
            raise CursorWireError(f"Cursor Agent v1 protobuf wire type {wire_type} is unsupported")
    return fields


def _consume_varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    for index in range(10):
        if offset >= len(data):
            raise CursorWireError("Cursor Agent v1 protobuf varint is truncated")
        byte = data[offset]
        offset += 1
        if index == 9 and byte > 1:
            raise CursorWireError("Cursor Agent v1 protobuf varint overflows uint64")
        value |= (byte & 0x7F) << (index * 7)
        if byte < 0x80:
            return value, offset
    raise CursorWireError("Cursor Agent v1 protobuf varint is oversized")
