from __future__ import annotations

import json
import math
import re
from collections.abc import AsyncGenerator
from typing import Never

import aiohttp

from app.core.clients.grok import _SSE_SEPARATOR_OVERLAP, _find_sse_separator
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_dict

_READ_CHUNK_BYTES = 64 * 1024
_MAX_FRAME_BYTES = 16 * 1024 * 1024
_MAX_STREAM_BYTES = 64 * 1024 * 1024
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_LINE_ENDING = re.compile(r"\r\n|\r|\n")
_KEEPALIVES = ("ping", "keepalive")


class GeminiWireError(ValueError):
    """Invalid or oversized Gemini wire data."""


def _unique_object(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    obj: dict[str, JsonValue] = {}
    for key, value in pairs:
        if key in obj or _SURROGATE.search(key):
            raise GeminiWireError()
        obj[key] = value
    return obj


def _reject_constant(_: str) -> Never:
    raise GeminiWireError()


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise GeminiWireError()
    return value


def _validate_strings(value: JsonValue) -> None:
    if isinstance(value, str):
        if _SURROGATE.search(value):
            raise GeminiWireError()
    elif isinstance(value, list):
        for item in value:
            _validate_strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            _validate_strings(item)


def parse_gemini_object(text: str) -> dict[str, JsonValue]:
    try:
        obj: object = json.loads(
            text, object_pairs_hook=_unique_object, parse_constant=_reject_constant, parse_float=_finite_float
        )
        if is_json_dict(obj):
            _validate_strings(obj)
            return obj
    except (ValueError, RecursionError):
        pass
    raise GeminiWireError()


def _utf8(raw: bytes | bytearray) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    raise GeminiWireError()


async def read_gemini_json(content: aiohttp.StreamReader, *, max_bytes: int = 16 * 1024 * 1024) -> dict[str, JsonValue]:
    if max_bytes <= 0:
        raise GeminiWireError()
    body = bytearray()
    async for chunk in content.iter_chunked(min(_READ_CHUNK_BYTES, max_bytes)):
        if len(body) + len(chunk) > max_bytes:
            raise GeminiWireError()
        body.extend(chunk)
    return parse_gemini_object(_utf8(body))


def _frame_payload(raw: bytearray) -> dict[str, JsonValue] | None:
    text = _utf8(raw)
    if "\x00" in text:
        raise GeminiWireError()
    if not text:
        return None
    event = None
    data: list[str] = []
    for line in _LINE_ENDING.split(text):
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "data":
            data.append(value)
        elif field == "event" and event is None and value in ("message", "error", *_KEEPALIVES):
            event = value
        else:
            raise GeminiWireError()
    if not data:
        if event is None or event in _KEEPALIVES:
            return None
        raise GeminiWireError()
    payload = parse_gemini_object("\n".join(data))
    if event == "error":
        error = payload.get("error")
        if not is_json_dict(error) or type(error.get("code")) is not int:
            raise GeminiWireError()
    if event in _KEEPALIVES:
        if payload:
            raise GeminiWireError()
        return None
    return payload


async def iter_gemini_sse(content: aiohttp.StreamReader) -> AsyncGenerator[dict[str, JsonValue], None]:
    """Read complete Gemini frames through EOF, including frames after STOP."""
    chunks = aiter(content.iter_chunked(_READ_CHUNK_BYTES))
    buffer = bytearray()
    scanned = total_bytes = 0
    while True:
        chunk = await anext(chunks, None)
        if chunk is not None:
            total_bytes += len(chunk)
            if total_bytes > _MAX_STREAM_BYTES:
                raise GeminiWireError()
            buffer.extend(chunk)
        while buffer:
            start = max(0, scanned - _SSE_SEPARATOR_OVERLAP)
            if start and buffer[start - 1 : start + 1] == b"\r\n":
                start -= 1
            if buffer[0] in (10, 13):
                separator = (0, 2 if buffer.startswith(b"\r\n") else 1)
            else:
                separator = _find_sse_separator(buffer, start)
            if separator is None:
                if len(buffer) > _MAX_FRAME_BYTES:
                    raise GeminiWireError()
                scanned = len(buffer)
                break
            index, length = separator
            end = index + length
            if end > _MAX_FRAME_BYTES:
                raise GeminiWireError()
            # A final CR can become CRLF with the next chunk; count it before yielding.
            if chunk is not None and end == len(buffer) and buffer[-1] == 13:
                scanned = len(buffer)
                break
            frame = buffer[:index]
            del buffer[:end]
            scanned = 0
            payload = _frame_payload(frame)
            if payload is not None:
                yield payload
        if chunk is None:
            if buffer:
                raise GeminiWireError()
            return
