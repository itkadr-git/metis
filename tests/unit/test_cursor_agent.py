"""Unit tests for the minimal Cursor Agent v1 Connect run transport.

The streaming tests drive a scripted native egress double so the wire shape
asserted here is exactly what :func:`stream_agent_run` sends and consumes;
the codec tests pin the field numbers against the reference-derived golden
bytes instead of re-encoding with the same helpers.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import gzip
import json
import logging
from dataclasses import dataclass, field
from typing import Any, cast

import pytest

from app.core.clients import cursor_agent
from app.core.clients.cursor_agent import (
    CURSOR_AGENT_CAPABILITY_BLOCKER_MESSAGE,
    CURSOR_AGENT_EARLY_END_MESSAGE,
    CURSOR_AGENT_FRAME_IDLE_TIMEOUT_SECONDS,
    CURSOR_AGENT_HTTP2_REQUIRED_MESSAGE,
    CURSOR_AGENT_IDLE_TIMEOUT_MESSAGE,
    CURSOR_AGENT_INVALID_RESPONSE_CODE,
    CURSOR_AGENT_RUN_PATH,
    CURSOR_AGENT_STREAM_LIMIT_MESSAGE,
    CURSOR_AGENT_TRUNCATED_STREAM_MESSAGE,
    CURSOR_AGENT_UNSUPPORTED_EXEC_MESSAGE,
    CURSOR_AGENT_UPSTREAM_ERROR_MESSAGE,
    CursorAgentCapabilityError,
    CursorAgentError,
    CursorAgentEvent,
    CursorAgentUsage,
    decode_agent_server_message,
    encode_agent_run_request,
    end_stream_error,
    frame_connect,
    parse_connect_frame,
    stream_agent_run,
)
from app.core.clients.native_egress import (
    NativeEgressRequest,
    NativeEgressResponse,
    NativeEgressTransportError,
    NativeEgressUnavailable,
    NativeEgressWebSocket,
    NativeWebSocketRequest,
    SubprocessNativeEgressClient,
)
from app.core.upstream_proxy import ResolvedProxyEndpoint, ResolvedUpstreamRoute

pytestmark = pytest.mark.unit

SECRET_ACCESS_TOKEN = "unit_test_agent_access_token_value"
UNIT_PROXY_USER = "unit_proxy_user"
UNIT_PROXY_PASSWORD = "unit_proxy_password"

_GOLDEN_RUN_REQUEST_HEX = (
    "0a4e0a00122e0a2c0a2a0a026869122430303030303030302d303030302d303030302d303030302d"
    "3030303030303030303030311a0c0a026d311a026d3122026d312a06636f6e762d314a040a026d31"
)


# --- protobuf fixture helpers (test-local, length-delimited only) ------------


def _pb_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _pb_bytes_field(field_number: int, value: bytes) -> bytes:
    return _pb_varint((field_number << 3) | 2) + _pb_varint(len(value)) + value


def _pb_varint_field(field_number: int, value: int) -> bytes:
    return _pb_varint((field_number << 3) | 0) + _pb_varint(value)


def _fields_of(payload: bytes) -> dict[int, list[bytes]]:
    fields: dict[int, list[bytes]] = {}
    position = 0
    while position < len(payload):
        tag = 0
        shift = 0
        while True:
            byte = payload[position]
            position += 1
            tag |= (byte & 0x7F) << shift
            if not byte & 0x80:
                break
            shift += 7
        field_number, wire_type = tag >> 3, tag & 0x07
        assert wire_type == 2, "test helper only supports length-delimited fields"
        length = payload[position]
        position += 1
        fields.setdefault(field_number, []).append(payload[position : position + length])
        position += length
    return fields


def _text_delta_frame(text: str) -> bytes:
    update = _pb_bytes_field(1, _pb_bytes_field(1, text.encode("utf-8")))
    return frame_connect(_pb_bytes_field(1, update))


_TURN_ENDED_TOKEN_FIELDS = {
    "input_tokens": 1,
    "output_tokens": 2,
    "cache_read_tokens": 3,
    "cache_write_tokens": 4,
    "reasoning_tokens": 5,
}


def _turn_ended_frame(**tokens: int) -> bytes:
    usage = b"".join(_pb_varint_field(_TURN_ENDED_TOKEN_FIELDS[name], value) for name, value in tokens.items())
    return frame_connect(_pb_bytes_field(1, _pb_bytes_field(14, usage)))


def _heartbeat_frame() -> bytes:
    return frame_connect(_pb_bytes_field(1, _pb_bytes_field(13, b"")))


def _end_stream_frame(payload: bytes = b"") -> bytes:
    return frame_connect(payload, flags=0x02)


def _exec_frame(field_number: int) -> bytes:
    return frame_connect(_pb_bytes_field(field_number, b""))


def _trailer(code: str, message: str) -> bytes:
    return json.dumps({"error": {"code": code, "message": message}}, separators=(",", ":")).encode("utf-8")


# --- scripted native egress double -------------------------------------------


@dataclass
class ScriptedNativeClient:
    """Native egress double driving ``NativeEgressResponse`` from an event queue."""

    status: int = 200
    http_version: str = "HTTP/2.0"
    frames: tuple[bytes, ...] = ()
    split_every: int | None = None
    stall_after_head: bool = False
    request_error: BaseException | None = None
    requests: list[NativeEgressRequest] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)
    finished: list[str] = field(default_factory=list)

    async def request(self, request: NativeEgressRequest) -> NativeEgressResponse:
        self.requests.append(request)
        if self.request_error is not None:
            raise self.request_error
        # The real client consumes the head event inside request() and hands the
        # response a queue that starts at the first body event.
        events: asyncio.Queue[dict[str, object] | BaseException] = asyncio.Queue()
        body = b"".join(self.frames)
        step = self.split_every if self.split_every is not None else max(len(body), 1)
        for offset in range(0, len(body), step):
            chunk = body[offset : offset + step]
            await events.put({"type": "chunk", "data": base64.b64encode(chunk).decode("ascii")})
        if not self.stall_after_head:
            await events.put({"type": "end"})
        return NativeEgressResponse(
            status=self.status,
            http_version=self.http_version,
            headers=(("content-type", "application/connect+proto"),),
            client=cast(SubprocessNativeEgressClient, self),
            request_id="1:1",
            generation=1,
            events=events,
        )

    async def websocket(self, request: NativeWebSocketRequest) -> NativeEgressWebSocket:
        del request
        raise NotImplementedError

    def _finish_request(
        self,
        request_id: str,
        generation: int,
        events: asyncio.Queue[dict[str, object] | BaseException],
    ) -> None:
        del generation, events
        self.finished.append(request_id)

    async def _cancel_request(
        self,
        request_id: str,
        generation: int,
        events: asyncio.Queue[dict[str, object] | BaseException],
    ) -> None:
        del generation, events
        self.cancelled.append(request_id)


async def _collect_events(client: ScriptedNativeClient, **kwargs: Any) -> list[CursorAgentEvent]:
    events: list[CursorAgentEvent] = []
    kwargs.setdefault("allow_direct_egress", True)  # the scripted client owns its egress
    stream = stream_agent_run(
        SECRET_ACCESS_TOKEN,
        model="m1",
        user_text="hi",
        conversation_id="conv-1",
        client_version="2026.01.01",
        native_egress_client=client,
        **kwargs,
    )
    async with contextlib.aclosing(stream) as owned:
        async for event in owned:
            events.append(event)
    return events


async def _collect_error(client: ScriptedNativeClient, **kwargs: Any) -> CursorAgentError:
    with pytest.raises(CursorAgentError) as excinfo:
        await _collect_events(client, **kwargs)
    return excinfo.value


# --- RunRequest encoding ------------------------------------------------------


def test_encode_run_request_matches_reference_golden_bytes() -> None:
    """Field numbers and layout are pinned to the reference, not re-derived."""
    payload = encode_agent_run_request(
        user_text="hi",
        model="m1",
        conversation_id="conv-1",
        message_id="00000000-0000-0000-0000-000000000001",
    )
    assert payload == bytes.fromhex(_GOLDEN_RUN_REQUEST_HEX)


def test_encode_run_request_layout_carries_text_model_conversation() -> None:
    payload = encode_agent_run_request(
        user_text="hi",
        model="m1",
        conversation_id="conv-1",
        message_id="00000000-0000-0000-0000-000000000001",
    )
    envelope = _fields_of(payload)
    assert list(envelope) == [1]  # AgentClientMessage.run_request only
    agent_run = _fields_of(envelope[1][0])
    assert sorted(agent_run) == [1, 2, 3, 5, 9]
    assert agent_run[1] == [b""]  # empty conversation_state for a fresh turn
    user_action = _fields_of(_fields_of(agent_run[2][0])[1][0])
    user_message = _fields_of(user_action[1][0])
    assert user_message[1] == [b"hi"]
    assert user_message[2] == [b"00000000-0000-0000-0000-000000000001"]
    model_details = _fields_of(agent_run[3][0])
    assert model_details == {1: [b"m1"], 3: [b"m1"], 4: [b"m1"]}
    assert agent_run[5] == [b"conv-1"]
    assert _fields_of(agent_run[9][0]) == {1: [b"m1"]}  # RequestedModel.model_id


def test_encode_run_request_encodes_raw_text_and_trims_model_fields() -> None:
    padded = encode_agent_run_request(user_text="  hi  ", model="  m1  ", conversation_id="  conv-1  ")
    trimmed = encode_agent_run_request(user_text="hi", model="m1", conversation_id="conv-1")
    agent_run_padded = _fields_of(_fields_of(padded)[1][0])
    agent_run_trimmed = _fields_of(_fields_of(trimmed)[1][0])
    user_message = _fields_of(_fields_of(_fields_of(agent_run_padded[2][0])[1][0])[1][0])
    assert user_message[1] == [b"  hi  "]  # user text is encoded verbatim
    assert agent_run_padded[3] == agent_run_trimmed[3]
    assert agent_run_padded[5] == agent_run_trimmed[5]


def test_encode_run_request_generates_unique_message_ids() -> None:
    first = encode_agent_run_request(user_text="hi", model="m1", conversation_id="conv-1")
    second = encode_agent_run_request(user_text="hi", model="m1", conversation_id="conv-1")
    assert first != second


@pytest.mark.parametrize(
    ("user_text", "model", "conversation_id"),
    [("  ", "m1", "conv-1"), ("hi", "  ", "conv-1"), ("hi", "m1", "  "), ("hi", "m1", "")],
)
def test_encode_run_request_rejects_blank_inputs(user_text: str, model: str, conversation_id: str) -> None:
    with pytest.raises(ValueError):
        encode_agent_run_request(user_text=user_text, model=model, conversation_id=conversation_id)


def test_encode_run_request_rejects_payload_over_connect_limit() -> None:
    with pytest.raises(ValueError):
        encode_agent_run_request(user_text="x" * (17 * 1024 * 1024), model="m1", conversation_id="conv-1")


# --- Connect binary framing ---------------------------------------------------


def test_frame_connect_parses_roundtrip() -> None:
    framed = frame_connect(b"payload", flags=0x02)
    assert framed[0] == 0x02
    assert int.from_bytes(framed[1:5], "big") == 7
    assert parse_connect_frame(framed) == (0x02, b"payload", 12)


def test_parse_connect_frame_requires_more_bytes_when_fragmented() -> None:
    framed = _text_delta_frame("hello")
    assert parse_connect_frame(framed[:4]) is None
    assert parse_connect_frame(framed[: len(framed) - 1]) is None
    flags, payload, consumed = parse_connect_frame(framed) or (0, b"", 0)
    assert flags == 0
    assert consumed == len(framed)
    assert payload == framed[5:]


def test_parse_connect_frame_rejects_oversize_declared_length_before_buffering() -> None:
    header = bytes([0x00]) + (16 * 1024 * 1024 + 1).to_bytes(4, "big")
    with pytest.raises(CursorAgentError) as excinfo:
        parse_connect_frame(header + b"tail")
    assert excinfo.value.code == CURSOR_AGENT_INVALID_RESPONSE_CODE


def test_frame_connect_rejects_oversize_payload() -> None:
    with pytest.raises(ValueError):
        frame_connect(b"\x00" * (16 * 1024 * 1024 + 1))


def test_compressed_frame_roundtrip_and_inflation_bound() -> None:
    payload = _pb_bytes_field(1, _pb_bytes_field(1, _pb_bytes_field(1, b"hi")))
    compressed = frame_connect(gzip.compress(payload), flags=0x01)
    flags, compressed_payload, _consumed = parse_connect_frame(compressed) or (0, b"", 0)
    assert flags == 0x01
    assert decode_agent_server_message(cursor_agent._decompress_frame_payload(compressed_payload)) == (
        CursorAgentEvent(kind="text", text="hi"),
    )
    bomb = frame_connect(gzip.compress(b"\x00" * (16 * 1024 * 1024 + 1)), flags=0x01)
    parsed = parse_connect_frame(bomb)
    assert parsed is not None
    with pytest.raises(CursorAgentError) as excinfo:
        cursor_agent._decompress_frame_payload(parsed[1])
    assert excinfo.value.code == CURSOR_AGENT_INVALID_RESPONSE_CODE


def test_compressed_frame_rejects_non_gzip_payload() -> None:
    with pytest.raises(CursorAgentError) as excinfo:
        cursor_agent._decompress_frame_payload(b"not-gzip")
    assert excinfo.value.code == CURSOR_AGENT_INVALID_RESPONSE_CODE


# --- server message decoding --------------------------------------------------


def test_decode_text_delta_emits_text_event() -> None:
    payload = _pb_bytes_field(1, _pb_bytes_field(1, _pb_bytes_field(1, "привет".encode("utf-8"))))
    assert decode_agent_server_message(payload) == (CursorAgentEvent(kind="text", text="привет"),)


def test_decode_empty_text_delta_emits_nothing() -> None:
    assert decode_agent_server_message(_pb_bytes_field(1, _pb_bytes_field(1, _pb_bytes_field(1, b"")))) == ()


def test_decode_invalid_utf8_text_delta_fails_closed() -> None:
    with pytest.raises(CursorAgentError) as excinfo:
        decode_agent_server_message(_pb_bytes_field(1, _pb_bytes_field(1, _pb_bytes_field(1, b"\xff"))))
    assert excinfo.value.code == CURSOR_AGENT_INVALID_RESPONSE_CODE


def test_decode_turn_ended_emits_terminal_event_with_usage() -> None:
    payload = _pb_bytes_field(
        1, _pb_bytes_field(14, _pb_varint_field(1, 11) + _pb_varint_field(2, 22) + _pb_varint_field(5, 55))
    )
    assert decode_agent_server_message(payload) == (
        CursorAgentEvent(
            kind="turn_ended",
            usage=CursorAgentUsage(input_tokens=11, output_tokens=22, reasoning_tokens=55),
        ),
    )


def test_decode_turn_ended_clamps_overflowing_varints() -> None:
    payload = _pb_bytes_field(1, _pb_bytes_field(14, _pb_varint_field(2, (1 << 64) - 1)))
    event = decode_agent_server_message(payload)[0]
    assert event.usage is not None
    assert event.usage.output_tokens == (1 << 63) - 1


def test_decode_ignores_heartbeat_and_unknown_updates() -> None:
    heartbeat = _pb_bytes_field(1, _pb_bytes_field(13, b""))
    unknown_update = _pb_bytes_field(1, _pb_bytes_field(99, b""))
    token_delta = _pb_bytes_field(1, _pb_bytes_field(8, _pb_varint_field(1, 5)))
    payload = heartbeat + unknown_update + token_delta + _pb_bytes_field(3, b"\x01\x02")
    assert decode_agent_server_message(payload) == ()


@pytest.mark.parametrize("field_number", [2, 4, 5, 7])
def test_decode_fails_closed_on_reply_required_server_frames(field_number: int) -> None:
    with pytest.raises(CursorAgentError) as excinfo:
        decode_agent_server_message(_pb_bytes_field(field_number, b"\x00"))
    assert excinfo.value.code == "unsupported_exec"
    assert excinfo.value.message == CURSOR_AGENT_UNSUPPORTED_EXEC_MESSAGE


def test_decode_rejects_malformed_wire_shapes() -> None:
    with pytest.raises(CursorAgentError):
        decode_agent_server_message(b"\x00")  # field number 0
    with pytest.raises(CursorAgentError):
        decode_agent_server_message(b"\x08\x80")  # truncated varint
    with pytest.raises(CursorAgentError):
        decode_agent_server_message(b"\x0b")  # group wire type is unsupported


# --- end-stream trailer -------------------------------------------------------


def test_end_stream_trailer_passes_allowlisted_code_and_drops_message() -> None:
    error = end_stream_error(_trailer("resource_exhausted", f"echo {SECRET_ACCESS_TOKEN}"))
    assert error is not None
    assert error.code == "resource_exhausted"
    assert error.message == CURSOR_AGENT_UPSTREAM_ERROR_MESSAGE
    assert SECRET_ACCESS_TOKEN not in str(error)


def test_end_stream_trailer_maps_unknown_code() -> None:
    error = end_stream_error(_trailer("hostile_code_injection", SECRET_ACCESS_TOKEN))
    assert error is not None
    assert error.code == "unknown"
    assert SECRET_ACCESS_TOKEN not in str(error)


@pytest.mark.parametrize("payload", [b"", b"{}", b'{"error": null}', b'{"metadata": {}}'])
def test_end_stream_clean_trailers_return_no_error(payload: bytes) -> None:
    assert end_stream_error(payload) is None


@pytest.mark.parametrize("payload", [b"not-json", b'{"error": "string"}', b"[1]"])
def test_end_stream_invalid_trailers_fail_closed(payload: bytes) -> None:
    with pytest.raises(CursorAgentError) as excinfo:
        end_stream_error(payload)
    assert excinfo.value.code == CURSOR_AGENT_INVALID_RESPONSE_CODE


# --- streaming over the native egress transport -------------------------------


async def test_stream_agent_run_sends_one_framed_run_request() -> None:
    client = ScriptedNativeClient(frames=(_turn_ended_frame(output_tokens=3), _end_stream_frame()))
    events = await _collect_events(client)
    assert [event.kind for event in events] == ["turn_ended"]
    assert len(client.requests) == 1
    request = client.requests[0]
    assert request.method == "POST"
    assert request.url == "https://api2.cursor.sh" + CURSOR_AGENT_RUN_PATH
    assert request.timeout_seconds == cursor_agent.CURSOR_AGENT_TIMEOUT_SECONDS
    assert request.proxy_url is None
    headers = dict(request.headers)
    assert headers["Content-Type"] == "application/connect+proto"
    assert headers["Connect-Protocol-Version"] == "1"
    assert headers["TE"] == "trailers"
    assert headers["Authorization"] == f"Bearer {SECRET_ACCESS_TOKEN}"
    assert headers["X-Ghost-Mode"] == "true"
    assert headers["X-Cursor-Client-Version"] == "2026.01.01"
    assert headers["X-Cursor-Client-Type"] == "cli"
    assert headers["X-Cursor-Streaming"] == "true"
    assert headers["Connect-Accept-Encoding"] == "gzip"
    assert headers["User-Agent"] == "connect-es/1.6.1"
    assert headers["Cookie"] == "CursorCookie=Cookie-" + SECRET_ACCESS_TOKEN[:15]
    body = request.body
    assert isinstance(body, bytes)
    flags, payload, consumed = parse_connect_frame(body) or (0, b"", 0)
    assert flags == 0
    assert consumed == len(body)
    agent_run = _fields_of(_fields_of(payload)[1][0])  # AgentClientMessage.run_request
    action = _fields_of(agent_run[2][0])  # ConversationAction.user_message_action
    user_message = _fields_of(_fields_of(action[1][0])[1][0])  # UserMessageAction.user_message
    assert user_message[1] == [b"hi"]
    assert user_message[2][0].hex().count("2d") == 4  # message id is a uuid string
    assert agent_run[5] == [b"conv-1"]


async def test_stream_agent_run_yields_text_then_terminal_across_fragments() -> None:
    client = ScriptedNativeClient(
        frames=(
            _heartbeat_frame(),
            _text_delta_frame("hello "),
            _text_delta_frame("world"),
            _turn_ended_frame(output_tokens=7),
            _end_stream_frame(),
        ),
        split_every=3,
    )
    events = await _collect_events(client)
    assert events == [
        CursorAgentEvent(kind="text", text="hello "),
        CursorAgentEvent(kind="text", text="world"),
        CursorAgentEvent(kind="turn_ended", usage=CursorAgentUsage(output_tokens=7)),
    ]


async def test_stream_agent_run_surfaces_trailer_error_after_turn_ended() -> None:
    client = ScriptedNativeClient(
        frames=(
            _text_delta_frame("hi"),
            _turn_ended_frame(),
            _end_stream_frame(_trailer("internal", SECRET_ACCESS_TOKEN)),
        )
    )
    error = await _collect_error(client)
    assert error.code == "internal"
    assert error.message == CURSOR_AGENT_UPSTREAM_ERROR_MESSAGE
    assert SECRET_ACCESS_TOKEN not in str(error)


async def test_stream_agent_run_rejects_end_stream_before_turn_ended() -> None:
    client = ScriptedNativeClient(frames=(_text_delta_frame("hi"), _end_stream_frame()))
    error = await _collect_error(client)
    assert error.code == CURSOR_AGENT_INVALID_RESPONSE_CODE
    assert error.message == CURSOR_AGENT_EARLY_END_MESSAGE


async def test_stream_agent_run_rejects_truncated_stream_without_trailer() -> None:
    client = ScriptedNativeClient(frames=(_text_delta_frame("hi"),))
    error = await _collect_error(client)
    assert error.code == "stream_truncated"
    assert error.message == CURSOR_AGENT_TRUNCATED_STREAM_MESSAGE


async def test_stream_agent_run_fails_closed_on_exec_frame() -> None:
    client = ScriptedNativeClient(frames=(_exec_frame(2), _end_stream_frame()))
    error = await _collect_error(client)
    assert error.code == "unsupported_exec"
    assert error.message == CURSOR_AGENT_UNSUPPORTED_EXEC_MESSAGE
    assert client.cancelled == ["1:1"]


async def test_stream_agent_run_requires_http2_response_head() -> None:
    client = ScriptedNativeClient(http_version="HTTP/1.1", frames=(_end_stream_frame(),))
    error = await _collect_error(client)
    assert isinstance(error, CursorAgentCapabilityError)
    assert error.code == "capability_unavailable"
    assert error.message == CURSOR_AGENT_HTTP2_REQUIRED_MESSAGE
    assert client.cancelled == ["1:1"]


async def test_stream_agent_run_maps_http_error_head_without_body_text() -> None:
    client = ScriptedNativeClient(status=401)
    error = await _collect_error(client)
    assert error.code == "http_401"
    assert error.status_code == 401
    assert error.message == "Cursor Agent v1 run failed with an upstream HTTP error"
    assert client.cancelled == ["1:1"]


async def test_stream_agent_run_reports_blocker_without_native_egress_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cursor_agent, "discover_native_egress_client", lambda: None)
    stream = stream_agent_run(
        SECRET_ACCESS_TOKEN,
        model="m1",
        user_text="hi",
        conversation_id="conv-1",
        client_version="2026.01.01",
        allow_direct_egress=True,
    )
    with pytest.raises(CursorAgentError) as excinfo:
        async for _event in stream:
            pass
    error = excinfo.value
    assert isinstance(error, CursorAgentCapabilityError)
    assert error.message == CURSOR_AGENT_CAPABILITY_BLOCKER_MESSAGE
    assert "HTTP/2" in error.message
    assert SECRET_ACCESS_TOKEN not in str(error)


async def test_stream_agent_run_maps_transport_failure_to_credential_free_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = ScriptedNativeClient(
        request_error=NativeEgressTransportError(f"proxy {UNIT_PROXY_USER}:{UNIT_PROXY_PASSWORD} refused")
    )
    with caplog.at_level(logging.WARNING, logger="app.core.clients.cursor_agent"):
        error = await _collect_error(client)
    assert error.code == "transport_error"
    assert error.message == "Could not reach the Cursor Agent v1 stream; check network/proxy egress"
    assert UNIT_PROXY_PASSWORD not in str(error)
    assert UNIT_PROXY_PASSWORD not in caplog.text
    assert any(
        record.levelname == "WARNING" and "exception_type=NativeEgressTransportError" in record.getMessage()
        for record in caplog.records
    )


async def test_stream_agent_run_reports_blocker_when_helper_raises_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class UnavailableClient(ScriptedNativeClient):
        async def request(self, request: NativeEgressRequest) -> NativeEgressResponse:
            del request
            raise NativeEgressUnavailable("codex-lb-native-egress")

    error = await _collect_error(UnavailableClient())
    assert isinstance(error, CursorAgentCapabilityError)
    assert error.message == CURSOR_AGENT_CAPABILITY_BLOCKER_MESSAGE


async def test_stream_agent_run_enforces_frame_idle_timeout() -> None:
    client = ScriptedNativeClient(stall_after_head=True)
    error = await _collect_error(client, idle_timeout_seconds=0.05)
    assert error.code == "idle_timeout"
    assert error.message == CURSOR_AGENT_IDLE_TIMEOUT_MESSAGE
    assert client.cancelled == ["1:1"]


async def test_stream_agent_run_enforces_total_stream_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cursor_agent, "CURSOR_AGENT_MAX_STREAM_BYTES", 8)
    client = ScriptedNativeClient(frames=(_text_delta_frame("hello"),))
    error = await _collect_error(client)
    assert error.code == "stream_limit_exceeded"
    assert error.message == CURSOR_AGENT_STREAM_LIMIT_MESSAGE
    assert client.cancelled == ["1:1"]


async def test_stream_agent_run_closes_response_on_consumer_break() -> None:
    client = ScriptedNativeClient(frames=(_text_delta_frame("a"), _text_delta_frame("b"), _end_stream_frame()))
    stream = stream_agent_run(
        SECRET_ACCESS_TOKEN,
        model="m1",
        user_text="hi",
        conversation_id="conv-1",
        client_version="2026.01.01",
        allow_direct_egress=True,
        native_egress_client=client,
    )
    async with contextlib.aclosing(stream) as owned:
        async for _event in owned:
            break
    assert client.cancelled == ["1:1"]


async def test_stream_agent_run_routes_request_through_resolved_proxy() -> None:
    endpoint = ResolvedProxyEndpoint(
        id="unit-ep",
        scheme="socks5",
        host="proxy.unit.test",
        port=1080,
        username=UNIT_PROXY_USER,
        password=UNIT_PROXY_PASSWORD,
    )
    route = ResolvedUpstreamRoute(mode="proxy", pool_id="unit-pool", endpoint=endpoint)
    client = ScriptedNativeClient(frames=(_turn_ended_frame(), _end_stream_frame()))
    stream = stream_agent_run(
        SECRET_ACCESS_TOKEN,
        model="m1",
        user_text="hi",
        conversation_id="conv-1",
        client_version="2026.01.01",
        route=route,
        native_egress_client=client,
    )
    async with contextlib.aclosing(stream) as owned:
        assert [event.kind async for event in owned] == ["turn_ended"]
    assert client.requests[0].proxy_url == endpoint.proxy_url
    assert UNIT_PROXY_PASSWORD not in str(client.requests[0].url)


async def test_stream_agent_run_requires_route_or_direct_egress_opt_in() -> None:
    client = ScriptedNativeClient()
    stream = stream_agent_run(
        SECRET_ACCESS_TOKEN,
        model="m1",
        user_text="hi",
        conversation_id="conv-1",
        client_version="2026.01.01",
        native_egress_client=client,
    )
    with pytest.raises(ValueError):
        async for _event in stream:
            pass
    assert client.requests == []


async def test_stream_agent_run_rejects_blank_token_and_client_version() -> None:
    for token, client_version in (("  ", "2026.01.01"), (SECRET_ACCESS_TOKEN, "  ")):
        stream = stream_agent_run(
            token,
            model="m1",
            user_text="hi",
            conversation_id="conv-1",
            client_version=client_version,
            allow_direct_egress=True,
            native_egress_client=ScriptedNativeClient(),
        )
        with pytest.raises(ValueError):
            async for _event in stream:
                pass


async def test_stream_agent_run_rejects_non_positive_timeouts() -> None:
    client = ScriptedNativeClient()
    with pytest.raises(ValueError):
        async for _event in stream_agent_run(
            SECRET_ACCESS_TOKEN,
            model="m1",
            user_text="hi",
            conversation_id="conv-1",
            client_version="2026.01.01",
            allow_direct_egress=True,
            native_egress_client=client,
            idle_timeout_seconds=0,
        ):
            pass
    assert client.requests == []


def test_frame_idle_default_matches_reference_runner_budget() -> None:
    assert CURSOR_AGENT_FRAME_IDLE_TIMEOUT_SECONDS == 90.0
