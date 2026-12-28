from __future__ import annotations

import re

from app.core.types import JsonValue
from app.core.utils.sse import ParsedSseBlock, format_sse_event, parse_sse_data_json

_INLINE_IMAGE = re.compile(r"data:image/[^,\s\"'<>]{1,256};base64,", re.ASCII | re.IGNORECASE)


def _contains_image(value: str) -> bool:
    return '"inlineData"' in value or '"inline_data"' in value or _INLINE_IMAGE.search(value) is not None


def image_safe_trace(payload_json: str) -> str:
    if '"input_image_mask"' in payload_json or ('"images"' in payload_json and '"mask"' in payload_json):
        return '{"redacted":"masked image edit"}'
    if _contains_image(payload_json):
        return '{"redacted":"inline image"}'
    return payload_json


def image_safe_error(message: str) -> str:
    if _contains_image(message):
        return "Upstream rejected the supplied image. Image data omitted."
    return message


def _safe_event_fields(value: JsonValue) -> JsonValue:
    if not isinstance(value, dict):
        return value
    updated = value
    for key in ("error", "response", "item", "output"):
        part = value.get(key)
        if isinstance(part, list):
            safe = [_safe_event_fields(item) for item in part]
            if all(a is b for a, b in zip(part, safe, strict=True)):
                continue
        elif isinstance(part, dict):
            safe = _safe_event_fields(part)
        else:
            continue
        if part is not safe:
            updated = {**updated, key: safe}
    message = value.get("message")
    if isinstance(message, str) and (cleaned := image_safe_error(message)) != message:
        updated = {**updated, "message": cleaned}
    return updated


def image_safe_error_event(block: str) -> str:
    if '"error"' not in block or '"message"' not in block:
        return block
    payload = parse_sse_data_json(block)
    if payload is None:
        return block
    safe = _safe_event_fields(payload)
    if safe is payload or not isinstance(safe, dict):
        return block
    return ParsedSseBlock(
        format_sse_event(safe),
        safe,
        is_local=isinstance(block, ParsedSseBlock) and block.is_local,
        response_id_is_local=isinstance(block, ParsedSseBlock) and block.response_id_is_local,
        is_upstream_keepalive=isinstance(block, ParsedSseBlock) and block.is_upstream_keepalive,
    )
