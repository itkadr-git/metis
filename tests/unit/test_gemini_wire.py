from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import cast

import aiohttp
import pytest

from app.modules.model_sources import gemini_wire as wire
from app.modules.model_sources.gemini_wire import GeminiWireError, iter_gemini_sse, read_gemini_json

pytestmark = pytest.mark.unit

_STOP = b'data: {"candidates":[{"finishReason":"STOP"}]}\n\n'


def _reader(*chunks: bytes, failure: BaseException | None = None) -> aiohttp.StreamReader:
    class Content:
        async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
            assert 0 < size <= 64 * 1024
            for chunk in chunks:
                for start in range(0, len(chunk), size):
                    yield chunk[start : start + size]
            if failure is not None:
                raise failure

    return cast(aiohttp.StreamReader, Content())


async def test_json_counts_wire_bytes_including_trailing_whitespace() -> None:
    body = '{"text":"привет"} '.encode()
    assert await read_gemini_json(_reader(body[:11], body[11:]), max_bytes=len(body)) == {"text": "привет"}
    with pytest.raises(GeminiWireError):
        await read_gemini_json(_reader(body[:-1], body[-1:]), max_bytes=len(body) - 1)


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"[]",
        b"null",
        b"{}{}",
        b'{"private":"\xff"}',
        b'{"a":1,"\\u0061":2}',
        b'{"private":[{"a":1,"a":2}]}',
        b'{"private":NaN}',
        b'{"private":-Infinity}',
        b'{"private":1e999}',
        b'{"private":["\\ud800"]}',
        b'{"\\udfff":0}',
        b'{"private":' + b"[" * 2000,
    ],
)
async def test_json_and_sse_reject_invalid_objects_without_diagnostics(body: bytes) -> None:
    with pytest.raises(GeminiWireError) as caught:
        await read_gemini_json(_reader(body))
    assert not caught.value.args and caught.value.__context__ is None
    with pytest.raises(GeminiWireError) as caught:
        await anext(iter_gemini_sse(_reader(b"data: " + body + b"\n\n")))
    assert not caught.value.args and caught.value.__context__ is None


@pytest.mark.parametrize("ending", [b"\n", b"\r", b"\r\n", b"\n\r\n", b"\r\n\n"])
async def test_fragmented_frames(ending: bytes) -> None:
    separator = ending * 2 if ending in (b"\n", b"\r", b"\r\n") else ending
    body = separator.join(
        [
            b": keepalive",
            b'event: message\r\ndata: {\r: comment\ndata:"text":"' + "猫".encode() + b'"\r\ndata: }',
            b'data: {"usageMetadata":{}}',
            b"",
        ]
    )
    for size in (1, 2, 7, len(body)):
        content = _reader(*(body[i : i + size] for i in range(0, len(body), size)))
        assert [obj async for obj in iter_gemini_sse(content)] == [{"text": "猫"}, {"usageMetadata": {}}]


async def test_keepalives_and_extra_blank_lines() -> None:
    body = b"\r\n\nevent: ping\r\r: comment\revent: keepalive\rdata: {}\r\n\r\n" + _STOP
    assert [obj async for obj in iter_gemini_sse(_reader(*(bytes([byte]) for byte in body)))] == [
        {"candidates": [{"finishReason": "STOP"}]}
    ]


async def test_late_error_reaches_projector() -> None:
    content = _reader(_STOP, b'event: error\ndata: {"error":{"code":429}}\n\n')
    assert [obj async for obj in iter_gemini_sse(content)] == [
        {"candidates": [{"finishReason": "STOP"}]},
        {"error": {"code": 429}},
    ]


@pytest.mark.parametrize(
    "tail",
    [
        b"data: {}",
        b"data: {}\r\n",
        b"data: {\n\n",
        b"data:\n\n",
        b"data:  \n\n",
        b"data: [DONE]\n\n",
        b": \xff\n\n",
        b": incomplete",
        b"garbage\n\n",
        b"event: error\n\n",
        b"event:error\ndata: {}\n\n",
        b'event:error\ndata:{"error":{}}\n\n',
        b'event:error\ndata:{"error":{"code":true}}\n\n',
        b"event:error\nevent:message\ndata: {}\n\n",
        b"event:unknown\ndata: {}\n\n",
        b"data: {}\nbad\n\n",
    ],
)
async def test_bad_tail_after_stop_is_never_clean_eof(tail: bytes) -> None:
    events = iter_gemini_sse(_reader(_STOP + tail))
    assert await anext(events) == {"candidates": [{"finishReason": "STOP"}]}
    with pytest.raises(GeminiWireError):
        await anext(events)


async def test_frame_limit_includes_separator_and_unterminated_buffer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wire, "_MAX_FRAME_BYTES", len(_STOP))
    assert len([obj async for obj in iter_gemini_sse(_reader(_STOP))]) == 1
    for oversized in (b": " + _STOP[1:], b":" * (len(_STOP) + 1)):
        with pytest.raises(GeminiWireError):
            await anext(iter_gemini_sse(_reader(oversized, failure=ConnectionError())))


async def test_frame_limit_counts_lf_after_fragmented_final_cr(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = b"data: {}\r\n\r"
    monkeypatch.setattr(wire, "_MAX_FRAME_BYTES", len(frame))
    assert [obj async for obj in iter_gemini_sse(_reader(frame))] == [{}]
    with pytest.raises(GeminiWireError):
        await anext(iter_gemini_sse(_reader(frame, b"\n")))


async def test_total_limit_counts_comments(monkeypatch: pytest.MonkeyPatch) -> None:
    ping = b": ping\n\n"
    monkeypatch.setattr(wire, "_MAX_STREAM_BYTES", len(_STOP + ping))
    assert len([obj async for obj in iter_gemini_sse(_reader(_STOP, ping))]) == 1
    events = iter_gemini_sse(_reader(_STOP, ping, ping))
    await anext(events)
    with pytest.raises(GeminiWireError):
        await anext(events)


@pytest.mark.parametrize("failure", [aiohttp.ClientPayloadError(), asyncio.CancelledError()])
async def test_read_failures_propagate(failure: BaseException) -> None:
    with pytest.raises(type(failure)):
        await read_gemini_json(_reader(b"{}", failure=failure))
    events = iter_gemini_sse(_reader(_STOP, failure=failure))
    await anext(events)
    with pytest.raises(type(failure)):
        await anext(events)
