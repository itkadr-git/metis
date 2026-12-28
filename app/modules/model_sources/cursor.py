"""Responses input shaping for stateless Cursor Agent v1 runs."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from dataclasses import dataclass

from app.core.clients.cursor_agent_v1.wire import (
    CURSOR_MAX_EXEC_ID_BYTES,
    CursorRunRequest,
    CursorToolDefinition,
    CursorWireError,
    encode_request_context_result,
    encode_run_request,
)
from app.core.openai.exceptions import ClientPayloadError
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.modules.model_sources.grok_policy import validate_grok_function_history


@dataclass(frozen=True, slots=True)
class CursorPreparedRun:
    request: CursorRunRequest
    max_pending_calls: int


def prepare_cursor_run(
    payload: Mapping[str, JsonValue], *, upstream_model: str, conversation_id: str
) -> CursorPreparedRun:
    if not upstream_model.strip() or not conversation_id.strip():
        raise ValueError("Cursor upstream model and conversation ID are required")
    try:
        upstream_model.encode("utf-8")
        conversation_id.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Cursor upstream model and conversation ID must be valid UTF-8") from None
    if payload.get("previous_response_id") is not None or payload.get("conversation") is not None:
        raise ClientPayloadError(
            "Cursor subscription uses the supplied Responses history instead of provider continuity IDs.",
            param="previous_response_id",
            code="cursor_continuity_unsupported",
        )
    text_options = payload.get("text")
    if is_json_mapping(text_options) and text_options.get("format") not in (None, {"type": "text"}):
        raise ClientPayloadError(
            "Cursor Agent v1 currently supports only the default text response format.",
            param="text.format",
            code="cursor_response_format_unsupported",
        )
    tools = _cursor_tools(payload.get("tools"), tool_choice=payload.get("tool_choice"))
    user_text, history = _cursor_history(payload.get("input"))
    instructions = payload.get("instructions")
    if isinstance(instructions, str):
        _require_utf8(instructions, param="instructions")
    request = CursorRunRequest(
        model=upstream_model,
        conversation_id=conversation_id,
        user_text=user_text,
        history_messages=history,
        tools=tools,
        system_text=instructions if isinstance(instructions, str) else "",
    )
    try:
        encode_run_request(request)
        encode_request_context_result(request, numeric_id=0xFFFFFFFF, exec_id="0" * CURSOR_MAX_EXEC_ID_BYTES)
    except (CursorWireError, UnicodeEncodeError):
        raise ClientPayloadError("Cursor request exceeds the Agent v1 wire limits.", param="input") from None
    if len(request.blob_store) > 4096 or sum(len(blob) for blob in request.blob_store.values()) > 64 * 1024 * 1024:
        raise ClientPayloadError("Cursor structured history exceeds the runner blob-store limits.", param="input")
    return CursorPreparedRun(request, 1 if payload.get("parallel_tool_calls") is False else 128)


def _cursor_tools(value: JsonValue, *, tool_choice: JsonValue) -> tuple[CursorToolDefinition, ...]:
    declarations = value if isinstance(value, list) else []
    if tool_choice not in (None, "auto", "none"):
        raise ClientPayloadError(
            "Cursor subscription supports tool_choice 'auto' or 'none' for declared function tools.",
            param="tool_choice",
            code="cursor_tool_choice_unsupported",
        )
    tools = []
    for index, declaration in enumerate(declarations):
        if not is_json_mapping(declaration) or declaration.get("type") != "function":
            raise ClientPayloadError(
                "Cursor subscription accepts only declared function tools.",
                param=f"tools[{index}]",
                code="cursor_tool_unsupported",
            )
        if declaration.get("strict") is True:
            raise ClientPayloadError(
                "Cursor Agent v1 cannot enforce strict function-schema mode.",
                param=f"tools[{index}].strict",
                code="cursor_tool_strict_unsupported",
            )
        name = declaration.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ClientPayloadError("Cursor function tool name is required.", param=f"tools[{index}].name")
        _require_utf8(name, param=f"tools[{index}].name")
        description = declaration.get("description")
        if isinstance(description, str):
            _require_utf8(description, param=f"tools[{index}].description")
        schema = declaration.get("parameters")
        if schema is None:
            schema = {"type": "object", "properties": {}}
        if not is_json_mapping(schema):
            raise ClientPayloadError(
                "Cursor function tool parameters must be a JSON Schema object.",
                param=f"tools[{index}].parameters",
            )
        tools.append(
            CursorToolDefinition(
                name=name,
                description=description if isinstance(description, str) else "",
                input_schema_json=_json_text(schema, param=f"tools[{index}].parameters"),
            )
        )
    return () if tool_choice == "none" else tuple(tools)


def _cursor_history(value: JsonValue) -> tuple[str, tuple[bytes, ...]]:
    if isinstance(value, str):
        if not value.strip():
            raise ClientPayloadError("Cursor requires a nonempty user turn.", param="input")
        _require_utf8(value, param="input")
        return value, ()
    if not isinstance(value, list) or not value:
        raise ClientPayloadError("Cursor requires a user turn in Responses input.", param="input")
    validate_grok_function_history(value)
    call_names = _call_names(value)
    latest_user = -1
    for index, item in enumerate(value):
        if _message_role(item) == "user":
            latest_user = index
    if latest_user < 0:
        raise ClientPayloadError("Cursor requires a user turn in Responses input.", param="input")
    user_text = _message_text(value[latest_user], index=latest_user, user=True)
    if not user_text.strip():
        raise ClientPayloadError("Cursor requires a nonempty user turn.", param=f"input[{latest_user}]")
    _require_utf8(user_text, param=f"input[{latest_user}]")
    last_item = value[-1]
    ends_with_result = is_json_mapping(last_item) and last_item.get("type") == "function_call_output"
    history = tuple(
        _history_message(item, index=index, call_names=call_names)
        for index, item in enumerate(value)
        if ends_with_result or index != latest_user
    )
    action = "Continue, using the tool results above." if ends_with_result else user_text
    return action, history


def _call_names(items: list[JsonValue]) -> dict[str, str]:
    names: dict[str, str] = {}
    for index, item in enumerate(items):
        if not is_json_mapping(item) or item.get("type") != "function_call":
            continue
        call_id = item.get("call_id")
        name = item.get("name")
        if not isinstance(call_id, str) or not isinstance(name, str) or not name.strip():
            raise ClientPayloadError("Cursor function calls require call_id and name.", param=f"input[{index}].call_id")
        names[call_id] = name
    return names


def _message_role(item: JsonValue) -> str | None:
    if not is_json_mapping(item):
        return None
    kind = item.get("type")
    if kind is not None and kind != "message":
        return None
    role = item.get("role")
    return role if isinstance(role, str) else None


def _message_text(item: JsonValue, *, index: int, user: bool) -> str:
    if not is_json_mapping(item):
        raise ClientPayloadError("Cursor message must be an object.", param=f"input[{index}]")
    content = item.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise ClientPayloadError("Cursor message content must be text or a list.", param=f"input[{index}].content")
    texts: list[str] = []
    for part_index, part in enumerate(content):
        if not is_json_mapping(part):
            raise ClientPayloadError("Cursor message content part must be an object.", param=f"input[{index}].content")
        kind = part.get("type")
        if kind in ("text", "input_text", "output_text") and isinstance(text := part.get("text"), str):
            texts.append(text)
            continue
        raise ClientPayloadError(
            "Cursor message media is not supported by this Agent v1 serving slice.",
            param=f"input[{index}].content[{part_index}]",
            code="cursor_media_unsupported",
        )
    return "\n".join(texts)


def _history_message(item: JsonValue, *, index: int, call_names: Mapping[str, str]) -> bytes:
    if not is_json_mapping(item):
        raise ClientPayloadError("Cursor history item must be an object.", param=f"input[{index}]")
    kind = item.get("type")
    if kind == "function_call":
        call_id = item.get("call_id")
        name = item.get("name")
        arguments = item.get("arguments")
        if not isinstance(call_id, str) or not isinstance(name, str) or not isinstance(arguments, str):
            raise ClientPayloadError("Cursor function call is incomplete.", param=f"input[{index}]")
        try:
            args = json.loads(arguments)
        except ValueError:
            raise ClientPayloadError("Cursor function arguments must be valid JSON.", param=f"input[{index}].arguments")
        if not isinstance(args, dict):
            raise ClientPayloadError("Cursor function arguments must be an object.", param=f"input[{index}].arguments")
        return _json_bytes(
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool-call",
                        "toolCallId": call_id,
                        "toolName": name,
                        "args": args,
                    }
                ],
            },
            param=f"input[{index}]",
        )
    if kind == "reasoning":
        if item.get("encrypted_content") is not None:
            raise ClientPayloadError(
                "Cursor does not accept encrypted reasoning from another provider.",
                param=f"input[{index}].encrypted_content",
                code="cursor_continuity_unsupported",
            )
        return _json_bytes(
            {"role": "assistant", "content": [{"type": "reasoning", "text": _reasoning_text(item, index=index)}]},
            param=f"input[{index}]",
        )
    if kind == "function_call_output":
        call_id = item.get("call_id")
        if not isinstance(call_id, str):
            raise ClientPayloadError("Cursor function result requires call_id.", param=f"input[{index}].call_id")
        result, media = _tool_output(item.get("output"), index=index)
        part: dict[str, JsonValue] = {
            "type": "tool-result",
            "toolCallId": call_id,
            "toolName": call_names.get(call_id, ""),
            "result": result,
        }
        if media:
            part["experimental_content"] = media
        return _json_bytes({"role": "tool", "content": [part]}, param=f"input[{index}]")
    role = _message_role(item)
    if role not in ("user", "assistant"):
        raise ClientPayloadError(
            "Cursor history supports user/assistant messages and function call items.", param=f"input[{index}]"
        )
    text = _message_text(item, index=index, user=role == "user")
    part_type = "text"
    return _json_bytes({"role": role, "content": [{"type": part_type, "text": text}]}, param=f"input[{index}]")


def _reasoning_text(item: Mapping[str, JsonValue], *, index: int) -> str:
    content = item.get("content")
    summary = item.get("summary")
    if content is not None and not isinstance(content, list):
        raise ClientPayloadError("Cursor reasoning content must be a list.", param=f"input[{index}].content")
    if summary is not None and not isinstance(summary, list):
        raise ClientPayloadError("Cursor reasoning summary must be a list.", param=f"input[{index}].summary")
    texts: list[str] = []
    for kind, parts in (("reasoning_text", content), ("summary_text", summary)):
        for part in parts or []:
            if is_json_mapping(part) and part.get("type") == kind and isinstance(text := part.get("text"), str):
                texts.append(text)
            else:
                raise ClientPayloadError("Cursor reasoning contains unsupported content.", param=f"input[{index}]")
    return "\n".join(texts)


def _tool_output(value: JsonValue, *, index: int) -> tuple[str, list[JsonValue]]:
    if isinstance(value, str):
        return value, []
    if not isinstance(value, list):
        raise ClientPayloadError(
            "Cursor function result must be text or content parts.", param=f"input[{index}].output"
        )
    texts = []
    media: list[JsonValue] = []
    for part_index, part in enumerate(value):
        if not is_json_mapping(part):
            raise ClientPayloadError("Cursor tool result part must be an object.", param=f"input[{index}].output")
        kind = part.get("type")
        if kind in ("text", "input_text", "output_text") and isinstance(text := part.get("text"), str):
            texts.append(text)
        elif kind == "input_image":
            media.append(_image_content(part, index=index, part_index=part_index))
        else:
            raise ClientPayloadError(
                "Cursor tool result contains an unsupported content part.",
                param=f"input[{index}].output[{part_index}]",
                code="cursor_media_unsupported",
            )
    return "\n".join(texts), media


def _image_content(part: Mapping[str, JsonValue], *, index: int, part_index: int) -> JsonValue:
    image_url = part.get("image_url")
    if is_json_mapping(image_url):
        image_url = image_url.get("url")
    if not isinstance(image_url, str) or not image_url.startswith("data:image/"):
        raise ClientPayloadError(
            "Cursor tool images must use inline base64 data URLs.",
            param=f"input[{index}].output[{part_index}].image_url",
            code="cursor_media_unsupported",
        )
    header, separator, encoded = image_url.partition(",")
    if not separator or not header.endswith(";base64"):
        raise ClientPayloadError("Cursor tool image data URL is invalid.", param=f"input[{index}].output")
    mime_type = header[5:-7]
    try:
        base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ClientPayloadError("Cursor tool image base64 is invalid.", param=f"input[{index}].output") from None
    if not mime_type.startswith("image/") or not encoded:
        raise ClientPayloadError(
            "Cursor tool image is empty or has an invalid MIME type.", param=f"input[{index}].output"
        )
    return {"type": "image", "image": encoded, "mimeType": mime_type}


def _require_utf8(value: str, *, param: str) -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ClientPayloadError("Cursor request text must be valid UTF-8.", param=param) from None


def _json_text(value: JsonValue, *, param: str) -> str:
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        encoded.encode("utf-8")
        return encoded
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise ClientPayloadError("Cursor request contains invalid JSON.", param=param) from None


def _json_bytes(value: JsonValue, *, param: str) -> bytes:
    try:
        return _json_text(value, param=param).encode("utf-8")
    except UnicodeEncodeError:
        raise ClientPayloadError("Cursor request text must be valid UTF-8.", param=param) from None
