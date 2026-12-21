"""Minimal Cursor Agent v1 Run streaming transport over Connect binary frames.

This increment owns exactly one upstream exchange: a single text turn of the
private ``agent.v1.AgentService/Run`` Connect stream. It builds one
``AgentClientMessage.run_request`` from a user text and a model id, frames it
with the Connect binary codec, reads the response stream and extracts text
deltas plus terminal events. Conversation lifecycle, history/checkpoint
blobs, tools, hosted search, caller-tool (MCP) execution and model-source
routing stay out of scope.

Protocol provenance: every field number below is pinned to the reference
implementation under ``refs/cursor-agent2api/cursoragentv1`` —
``proto/agent.proto`` (pin ``33cc6b9a043a74e00a157e72ca909272796d8461``,
MIT), ``wire.go`` (``encodeRunRequest``), ``connect.go`` (framing) and
``protocol.go`` (server message decoding). No field numbers are invented
here.

Wire facts encoded by this module:

- ``AgentClientMessage.run_request = 1`` wraps ``AgentRunRequest``:
  ``conversation_state = 1`` (empty for a fresh single turn), ``action = 2``
  (``user_message_action = 1`` → ``UserMessageAction.user_message = 1`` →
  ``UserMessage.text = 1`` with ``UserMessage.message_id = 2``),
  ``model_details = 3`` (``ModelDetails`` fields ``1/3/4`` all carry the
  selected model id), ``conversation_id = 5`` and ``requested_model = 9``
  (``RequestedModel.model_id = 1``).
- The server stream is ``AgentServerMessage``: ``interaction_update = 1``
  with the ``InteractionUpdate`` oneof ``text_delta = 1`` (``text = 1``),
  ``heartbeat = 13`` and ``turn_ended = 14`` (``TurnEndedUpdate`` token
  fields ``1``-``5``). ``exec_server_message = 2``, ``kv_server_message =
  4``, ``exec_server_control_message = 5`` and ``interaction_query = 7``
  require a client reply in the full protocol; this minimal transport cannot
  produce those replies, so their arrival fails closed with a typed error
  instead of silently stalling while upstream waits. ``checkpoint = 3`` and
  unknown envelope fields carry no reply obligation and are skipped
  (protobuf forward compatibility).
- Connect binary framing: a 5-byte header (one flag byte plus a big-endian
  uint32 length) precedes each payload; flag ``0x01`` marks a gzip-compressed
  payload and flag ``0x02`` marks the JSON end-stream trailer. Payloads are
  bounded at 16 MiB in both directions, and gzip inflation is bounded too.

Transport boundary: this endpoint is exercised over HTTP/2 (the reference
opens it with an HTTP/2-only transport and ``TE: trailers``). Of the
transports available to this project only the optional native egress helper
(``codex-lb-native-egress``; reqwest over rustls negotiating HTTP/2 via
ALPN) can carry it: aiohttp has no HTTP/2 support and ``h2`` exists only in
the dev dependency group. When the helper is absent this module raises
:class:`CursorAgentCapabilityError` naming that blocker instead of silently
degrading to HTTP/1.1, and it additionally verifies the ``HTTP/2`` response
version reported by the helper before streaming any frames.

Known limitation carried by the one-shot egress request body: the reference
client keeps the request body open and emits application-level heartbeats
(``AgentClientMessage.client_heartbeat = 7``) every 5 seconds. The native
egress request API has no incremental body writes, so this transport
half-closes after the RunRequest frame and sends no application heartbeats;
whether upstream keeps long thinking pauses alive without them is unverified
(the helper's HTTP/2 PING keep-alive still covers the transport layer). The
idle-frame and total-size bounds below fail the stream deterministically.

Credential safety: the access token travels only in the ``Authorization``
header and the derived ``CursorCookie`` value (the documented 15-character
token-prefix cookie of the reference client) and is never logged. Transport
and protocol failures carry fixed client-side messages; upstream trailer
text is dropped and only an allowlisted Connect error code passes through.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
import zlib
from collections.abc import AsyncGenerator, Iterator
from dataclasses import dataclass
from typing import Final, Literal

from app.core.clients.codex import require_route_or_direct_egress_opt_in
from app.core.clients.cursor import CURSOR_API_BASE_URL
from app.core.clients.native_egress import (
    NativeEgressClient,
    NativeEgressError,
    NativeEgressRequest,
    NativeEgressUnavailable,
    discover_native_egress_client,
)
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.request_id import get_request_id
from app.core.utils.shared_future import _await_cleanup_deferring_cancellation

logger = logging.getLogger(__name__)

# Public Cursor API host and the Agent v1 Connect streaming endpoint.
CURSOR_AGENT_RUN_PATH: Final[str] = "/agent.v1.AgentService/Run"
# Connect-RPC binary protocol headers of the reference opener (stream.go).
CURSOR_AGENT_CONTENT_TYPE: Final[str] = "application/connect+proto"
CURSOR_AGENT_CONNECT_PROTOCOL_VERSION: Final[str] = "1"
CURSOR_AGENT_CLIENT_TYPE: Final[str] = "cli"
CURSOR_AGENT_USER_AGENT: Final[str] = "connect-es/1.6.1"

# Deadline for dispatch plus the response head; the frame gap deadline below
# governs the streaming phase. Fixed like the sibling Cursor clients (P2).
CURSOR_AGENT_TIMEOUT_SECONDS: Final[float] = 30.0
# Mirrors the reference runner's defaultFrameIdleTimeout: the stream fails
# when no Connect frame arrives within this budget (runner.go).
CURSOR_AGENT_FRAME_IDLE_TIMEOUT_SECONDS: Final[float] = 90.0
# Generous client-side bound on total response bytes of one run; the frame
# limit alone bounds memory but not an endless trickle of small frames.
CURSOR_AGENT_MAX_STREAM_BYTES: Final[int] = 64 * 1024 * 1024

# Fixed credential-safe failure codes (mirrors the Cursor client family).
CURSOR_AGENT_TRANSPORT_ERROR_CODE: Final[str] = "transport_error"
CURSOR_AGENT_INVALID_RESPONSE_CODE: Final[str] = "invalid_response"
CURSOR_AGENT_CAPABILITY_ERROR_CODE: Final[str] = "capability_unavailable"
CURSOR_AGENT_UNSUPPORTED_EXEC_CODE: Final[str] = "unsupported_exec"
CURSOR_AGENT_IDLE_TIMEOUT_CODE: Final[str] = "idle_timeout"
CURSOR_AGENT_STREAM_LIMIT_CODE: Final[str] = "stream_limit_exceeded"
# The HTTP body ended without a Connect end-stream trailer: distinct from
# ``transport_error`` so consumers can tell a truncated stream from a
# connection that never produced one (the serving adapter mirrors the Grok
# relay's clean-end-after-start truncation behavior on this code).
CURSOR_AGENT_STREAM_TRUNCATED_CODE: Final[str] = "stream_truncated"

CURSOR_AGENT_TRANSPORT_ERROR_MESSAGE: Final[str] = (
    "Could not reach the Cursor Agent v1 stream; check network/proxy egress"
)
CURSOR_AGENT_CAPABILITY_BLOCKER_MESSAGE: Final[str] = (
    "Cursor Agent v1 streaming requires HTTP/2 Connect egress: the optional native egress helper "
    "(codex-lb-native-egress) was not found, aiohttp cannot negotiate HTTP/2, and the h2 library "
    "exists only as a dev dependency, so no usable transport is installed"
)
CURSOR_AGENT_HTTP2_REQUIRED_MESSAGE: Final[str] = (
    "Cursor Agent v1 requires an HTTP/2 upstream response; the egress helper negotiated a lower version"
)
CURSOR_AGENT_UNSUPPORTED_EXEC_MESSAGE: Final[str] = (
    "Cursor Agent v1 upstream requested an exec interaction the minimal text transport cannot answer"
)
CURSOR_AGENT_IDLE_TIMEOUT_MESSAGE: Final[str] = "Cursor Agent v1 stream stalled beyond the frame idle timeout"
CURSOR_AGENT_STREAM_LIMIT_MESSAGE: Final[str] = "Cursor Agent v1 stream exceeded the total response size limit"
CURSOR_AGENT_TRUNCATED_STREAM_MESSAGE: Final[str] = "Cursor Agent v1 stream closed without a Connect end-stream trailer"
CURSOR_AGENT_EARLY_END_MESSAGE: Final[str] = "Cursor Agent v1 stream ended before the turn terminal event"
CURSOR_AGENT_UPSTREAM_ERROR_MESSAGE: Final[str] = "Cursor Agent v1 upstream ended the run with an error"

# Connect protocol error codes that may pass through as the typed code
# (same allowlist as the auth/usage Cursor client).
_KNOWN_CONNECT_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "aborted",
        "already_exists",
        "canceled",
        "data_loss",
        "deadline_exceeded",
        "failed_precondition",
        "internal",
        "invalid_argument",
        "not_found",
        "out_of_range",
        "permission_denied",
        "resource_exhausted",
        "unauthenticated",
        "unavailable",
        "unknown",
        "unimplemented",
    }
)

# --- AgentClientMessage / AgentRunRequest field numbers (proto/agent.proto,
# --- wire.go encodeRunRequest). Not invented: each number is pinned above.
_AGENT_CLIENT_RUN_REQUEST_FIELD: Final[int] = 1
_RUN_CONVERSATION_STATE_FIELD: Final[int] = 1
_RUN_ACTION_FIELD: Final[int] = 2
_RUN_MODEL_DETAILS_FIELD: Final[int] = 3
_RUN_CONVERSATION_ID_FIELD: Final[int] = 5
_RUN_REQUESTED_MODEL_FIELD: Final[int] = 9
_ACTION_USER_MESSAGE_FIELD: Final[int] = 1
_USER_MESSAGE_ACTION_USER_MESSAGE_FIELD: Final[int] = 1
_USER_MESSAGE_TEXT_FIELD: Final[int] = 1
_USER_MESSAGE_MESSAGE_ID_FIELD: Final[int] = 2
_MODEL_DETAILS_FIELDS: Final[tuple[int, ...]] = (1, 3, 4)
_REQUESTED_MODEL_MODEL_ID_FIELD: Final[int] = 1

# --- AgentServerMessage field numbers (proto/agent.proto, wire.go, protocol.go).
_SERVER_INTERACTION_UPDATE_FIELD: Final[int] = 1
_SERVER_EXEC_FIELD: Final[int] = 2
_SERVER_CHECKPOINT_FIELD: Final[int] = 3
_SERVER_KV_FIELD: Final[int] = 4
_SERVER_EXEC_CONTROL_FIELD: Final[int] = 5
_SERVER_INTERACTION_QUERY_FIELD: Final[int] = 7
_REPLY_REQUIRED_SERVER_FIELDS: Final[frozenset[int]] = frozenset(
    {_SERVER_EXEC_FIELD, _SERVER_KV_FIELD, _SERVER_EXEC_CONTROL_FIELD, _SERVER_INTERACTION_QUERY_FIELD}
)

# --- InteractionUpdate oneof members this increment consumes.
_INTERACTION_TEXT_DELTA_FIELD: Final[int] = 1
_INTERACTION_HEARTBEAT_FIELD: Final[int] = 13
_INTERACTION_TURN_ENDED_FIELD: Final[int] = 14
_TURN_ENDED_USAGE_FIELDS: Final[tuple[int, ...]] = (1, 2, 3, 4, 5)
_TEXT_DELTA_TEXT_FIELD: Final[int] = 1

# --- Connect binary framing constants (connect.go).
_CONNECT_COMPRESSION_FLAG: Final[int] = 0x01
_CONNECT_END_STREAM_FLAG: Final[int] = 0x02
_CONNECT_HEADER_SIZE: Final[int] = 5
_CONNECT_MAX_PAYLOAD_SIZE: Final[int] = 16 * 1024 * 1024

# --- Protobuf wire bounds (protowire semantics).
_WIRE_TYPE_VARINT: Final[int] = 0
_WIRE_TYPE_FIXED64: Final[int] = 1
_WIRE_TYPE_BYTES: Final[int] = 2
_WIRE_TYPE_FIXED32: Final[int] = 5
_MAX_FIELD_NUMBER: Final[int] = (1 << 29) - 1
_MAX_UINT64: Final[int] = (1 << 64) - 1
_MAX_INT64: Final[int] = (1 << 63) - 1

_EventKind = Literal["text", "turn_ended"]


class CursorAgentError(Exception):
    """Credential-safe failure of one Cursor Agent v1 run stream.

    ``message`` is a fixed client-side string: upstream trailer text, frame
    payloads, URLs and token values are never carried. ``code`` is the
    upstream Connect error code only when it matches a known protocol
    identifier, else one of the module's fixed codes. ``status_code``
    preserves the HTTP status of a non-200 response head.
    """

    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class CursorAgentCapabilityError(CursorAgentError):
    """No installed transport can serve the HTTP/2 Connect stream.

    Raised instead of silently degrading to HTTP/1.1: the message names the
    exact missing capability so the operator can install the native egress
    helper deliberately.
    """


@dataclass(frozen=True, slots=True)
class CursorAgentUsage:
    """Token counts of ``TurnEndedUpdate`` (fields 1-5); absent stays ``None``."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    reasoning_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class CursorAgentEvent:
    """One extracted streaming event.

    ``text`` carries a non-empty ``text_delta``; ``turn_ended`` is the
    terminal event and may carry usage. Everything else (heartbeats, thinking
    and token updates, checkpoints) is outside this increment's extraction
    contract.
    """

    kind: _EventKind
    text: str | None = None
    usage: CursorAgentUsage | None = None


def _append_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _append_tag(field_number: int, wire_type: int) -> bytes:
    return _append_varint((field_number << 3) | wire_type)


def _append_bytes_field(dst: bytearray, field_number: int, value: bytes) -> bytearray:
    dst += _append_tag(field_number, _WIRE_TYPE_BYTES)
    dst += _append_varint(len(value))
    dst += value
    return dst


def _append_string_field(dst: bytearray, field_number: int, value: str) -> bytearray:
    # Empty strings are skipped, mirroring the reference appendStringField.
    if value == "":
        return dst
    return _append_bytes_field(dst, field_number, value.encode("utf-8"))


def encode_agent_run_request(
    *,
    user_text: str,
    model: str,
    conversation_id: str,
    message_id: str | None = None,
) -> bytes:
    """Build one ``AgentClientMessage.run_request`` for a fresh text turn.

    The layout mirrors the reference ``encodeRunRequest`` exactly: an empty
    ``conversation_state`` (no history and no checkpoint), a
    ``user_message_action`` wrapping ``UserMessage{text, message_id}`` with
    the user text encoded verbatim, the trimmed model id repeated into
    ``ModelDetails`` fields 1/3/4, the trimmed conversation id and a
    ``RequestedModel{model_id}``. History, tools and hosted-search policy are
    later increments. Caller misuse raises ``ValueError``.
    """
    if not user_text.strip():
        raise ValueError("Cursor Agent v1 run requires non-empty user text")
    trimmed_model = model.strip()
    if not trimmed_model:
        raise ValueError("Cursor Agent v1 run requires a model id")
    trimmed_conversation_id = conversation_id.strip()
    if not trimmed_conversation_id:
        raise ValueError("Cursor Agent v1 run requires a conversation id")
    resolved_message_id = str(uuid.uuid4()) if message_id is None else message_id
    if not resolved_message_id.strip():
        raise ValueError("Cursor Agent v1 run requires a non-empty message id")

    user_message = bytearray()
    _append_string_field(user_message, _USER_MESSAGE_TEXT_FIELD, user_text)
    _append_string_field(user_message, _USER_MESSAGE_MESSAGE_ID_FIELD, resolved_message_id)
    user_action = _append_bytes_field(bytearray(), _USER_MESSAGE_ACTION_USER_MESSAGE_FIELD, bytes(user_message))
    action = _append_bytes_field(bytearray(), _ACTION_USER_MESSAGE_FIELD, bytes(user_action))

    model_details = bytearray()
    for field_number in _MODEL_DETAILS_FIELDS:
        _append_string_field(model_details, field_number, trimmed_model)
    requested_model = _append_string_field(bytearray(), _REQUESTED_MODEL_MODEL_ID_FIELD, trimmed_model)

    agent_run = bytearray()
    _append_bytes_field(agent_run, _RUN_CONVERSATION_STATE_FIELD, b"")
    _append_bytes_field(agent_run, _RUN_ACTION_FIELD, bytes(action))
    _append_bytes_field(agent_run, _RUN_MODEL_DETAILS_FIELD, bytes(model_details))
    _append_string_field(agent_run, _RUN_CONVERSATION_ID_FIELD, trimmed_conversation_id)
    _append_bytes_field(agent_run, _RUN_REQUESTED_MODEL_FIELD, bytes(requested_model))
    envelope = _append_bytes_field(bytearray(), _AGENT_CLIENT_RUN_REQUEST_FIELD, bytes(agent_run))
    if len(envelope) > _CONNECT_MAX_PAYLOAD_SIZE:
        raise ValueError("Cursor Agent v1 run request exceeds the 16 MiB Connect payload limit")
    return bytes(envelope)


def frame_connect(payload: bytes, *, flags: int = 0) -> bytes:
    """Wrap one Connect binary frame: flag byte + big-endian uint32 length."""
    if len(payload) > _CONNECT_MAX_PAYLOAD_SIZE:
        raise ValueError("Connect frame payload exceeds the 16 MiB limit")
    return bytes([flags & 0xFF]) + len(payload).to_bytes(4, "big") + payload


def parse_connect_frame(buffer: bytes | bytearray) -> tuple[int, bytes, int] | None:
    """Parse one complete Connect frame from the head of ``buffer``.

    Returns ``(flags, payload, consumed)`` or ``None`` when more bytes are
    needed. A declared length above the 16 MiB Connect limit raises before
    any payload byte is copied, so a hostile length header can never make
    this transport buffer an unbounded frame.
    """
    if len(buffer) < _CONNECT_HEADER_SIZE:
        return None
    flags = int(buffer[0])
    length = int.from_bytes(bytes(buffer[1:_CONNECT_HEADER_SIZE]), "big")
    if length > _CONNECT_MAX_PAYLOAD_SIZE:
        raise CursorAgentError(
            CURSOR_AGENT_INVALID_RESPONSE_CODE,
            "Cursor Agent v1 Connect frame exceeds the 16 MiB payload limit",
        )
    total = _CONNECT_HEADER_SIZE + length
    if len(buffer) < total:
        return None
    return flags, bytes(buffer[_CONNECT_HEADER_SIZE:total]), total


def _decompress_frame_payload(payload: bytes) -> bytes:
    """Inflate one gzip-flagged Connect frame, bounded at the 16 MiB limit."""
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    decoded = bytearray()
    data = payload
    try:
        while True:
            decoded += decompressor.decompress(data, _CONNECT_MAX_PAYLOAD_SIZE - len(decoded) + 1)
            if len(decoded) > _CONNECT_MAX_PAYLOAD_SIZE:
                raise CursorAgentError(
                    CURSOR_AGENT_INVALID_RESPONSE_CODE,
                    "Decompressed Cursor Agent v1 frame exceeds the 16 MiB payload limit",
                )
            data = decompressor.unconsumed_tail
            if not data:
                break
        if not decompressor.eof:
            raise CursorAgentError(CURSOR_AGENT_INVALID_RESPONSE_CODE, "Cursor Agent v1 compressed frame is truncated")
    except zlib.error as exc:
        raise CursorAgentError(
            CURSOR_AGENT_INVALID_RESPONSE_CODE, "Cursor Agent v1 compressed frame is invalid"
        ) from exc
    return bytes(decoded)


def _consume_varint(data: bytes, position: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if position >= len(data):
            raise CursorAgentError(CURSOR_AGENT_INVALID_RESPONSE_CODE, "Cursor Agent v1 protobuf varint is truncated")
        byte = data[position]
        position += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            if result > _MAX_UINT64:
                raise CursorAgentError(
                    CURSOR_AGENT_INVALID_RESPONSE_CODE, "Cursor Agent v1 protobuf varint exceeds 64 bits"
                )
            return result, position
        shift += 7
        if shift >= 64:
            raise CursorAgentError(CURSOR_AGENT_INVALID_RESPONSE_CODE, "Cursor Agent v1 protobuf varint is too long")


def _iter_fields(data: bytes) -> Iterator[tuple[int, int, bytes]]:
    """Yield ``(field_number, wire_type, raw_value)`` triples of one message.

    Raw values are varint bytes or length-delimited slices; fixed-width wire
    types are yielded as their raw slices. Wire types 3/4 (groups) are
    rejected: proto3 never emits them and a hostile stream must not steer
    the parser into recursion-shaped input.
    """
    position = 0
    total = len(data)
    while position < total:
        tag, position = _consume_varint(data, position)
        field_number = tag >> 3
        wire_type = tag & 0x07
        if field_number == 0 or field_number > _MAX_FIELD_NUMBER:
            raise CursorAgentError(
                CURSOR_AGENT_INVALID_RESPONSE_CODE, "Cursor Agent v1 protobuf field number is invalid"
            )
        if wire_type == _WIRE_TYPE_VARINT:
            start = position
            _, position = _consume_varint(data, position)
            yield field_number, wire_type, data[start:position]
        elif wire_type == _WIRE_TYPE_BYTES:
            length, position = _consume_varint(data, position)
            end = position + length
            if end > total:
                raise CursorAgentError(
                    CURSOR_AGENT_INVALID_RESPONSE_CODE, "Cursor Agent v1 protobuf field is truncated"
                )
            yield field_number, wire_type, data[position:end]
            position = end
        elif wire_type in (_WIRE_TYPE_FIXED32, _WIRE_TYPE_FIXED64):
            width = 4 if wire_type == _WIRE_TYPE_FIXED32 else 8
            end = position + width
            if end > total:
                raise CursorAgentError(
                    CURSOR_AGENT_INVALID_RESPONSE_CODE, "Cursor Agent v1 protobuf field is truncated"
                )
            yield field_number, wire_type, data[position:end]
            position = end
        else:
            raise CursorAgentError(
                CURSOR_AGENT_INVALID_RESPONSE_CODE, "Cursor Agent v1 protobuf wire type is unsupported"
            )


def decode_agent_server_message(payload: bytes) -> tuple[CursorAgentEvent, ...]:
    """Extract text and terminal events from one ``AgentServerMessage``.

    ``interaction_update`` frames surface ``text_delta`` as a text event and
    ``turn_ended`` (with its verified token fields 1-5) as the terminal
    event; heartbeats, thinking/token/step updates and unknown update kinds
    are notifications without terminal meaning and are skipped. Frames that
    the full protocol must answer — ``exec_server_message`` (2),
    ``kv_server_message`` (4), ``exec_server_control_message`` (5) and
    ``interaction_query`` (7) — fail closed: this minimal transport cannot
    produce those replies and must not appear to make progress while upstream
    waits for one.
    """
    events: list[CursorAgentEvent] = []
    for field_number, wire_type, value in _iter_fields(payload):
        if wire_type != _WIRE_TYPE_BYTES:
            continue
        if field_number == _SERVER_INTERACTION_UPDATE_FIELD:
            event = _decode_interaction_update(value)
            if event is not None:
                events.append(event)
        elif field_number in _REPLY_REQUIRED_SERVER_FIELDS:
            raise CursorAgentError(CURSOR_AGENT_UNSUPPORTED_EXEC_CODE, CURSOR_AGENT_UNSUPPORTED_EXEC_MESSAGE)
    return tuple(events)


def _decode_interaction_update(data: bytes) -> CursorAgentEvent | None:
    for field_number, wire_type, value in _iter_fields(data):
        if wire_type != _WIRE_TYPE_BYTES:
            continue
        if field_number == _INTERACTION_TEXT_DELTA_FIELD:
            text = _decode_text_message(value)
            if text:
                return CursorAgentEvent(kind="text", text=text)
        elif field_number == _INTERACTION_TURN_ENDED_FIELD:
            return CursorAgentEvent(kind="turn_ended", usage=_decode_turn_ended_usage(value))
        # Heartbeat (13) and every other notification kind carry no terminal
        # meaning; keep scanning instead of masking a later oneof member.
    return None


def _decode_text_message(data: bytes) -> str:
    for field_number, wire_type, value in _iter_fields(data):
        if field_number == _TEXT_DELTA_TEXT_FIELD and wire_type == _WIRE_TYPE_BYTES:
            try:
                return value.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise CursorAgentError(
                    CURSOR_AGENT_INVALID_RESPONSE_CODE, "Cursor Agent v1 text delta is not valid UTF-8"
                ) from exc
    return ""


def _decode_turn_ended_usage(data: bytes) -> CursorAgentUsage:
    tokens: dict[int, int] = {}
    for field_number, wire_type, value in _iter_fields(data):
        if wire_type != _WIRE_TYPE_VARINT or field_number not in _TURN_ENDED_USAGE_FIELDS:
            continue
        amount, _ = _consume_varint(value, 0)
        # Clamp like the reference decodeInt64 instead of wrapping around.
        tokens[field_number] = min(amount, _MAX_INT64)
    return CursorAgentUsage(
        input_tokens=tokens.get(1),
        output_tokens=tokens.get(2),
        cache_read_tokens=tokens.get(3),
        cache_write_tokens=tokens.get(4),
        reasoning_tokens=tokens.get(5),
    )


def end_stream_error(payload: bytes) -> CursorAgentError | None:
    """Map a Connect end-stream trailer to a credential-safe error.

    The trailer JSON is parsed only to find ``error.code``; the upstream
    message text is dropped (a buggy or hostile endpoint could echo the
    access token into it) and the code passes through only when it matches a
    known Connect protocol identifier. An empty payload or an ``error``-free
    trailer is a clean end.
    """
    if not payload:
        return None
    try:
        trailer = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CursorAgentError(
            CURSOR_AGENT_INVALID_RESPONSE_CODE, "Cursor Agent v1 Connect end-stream trailer is invalid"
        ) from exc
    if not isinstance(trailer, dict):
        raise CursorAgentError(
            CURSOR_AGENT_INVALID_RESPONSE_CODE, "Cursor Agent v1 Connect end-stream trailer is invalid"
        )
    error = trailer.get("error")
    if error is None:
        return None
    if not isinstance(error, dict):
        raise CursorAgentError(
            CURSOR_AGENT_INVALID_RESPONSE_CODE, "Cursor Agent v1 Connect end-stream trailer is invalid"
        )
    code = error.get("code")
    stripped = code.strip() if isinstance(code, str) else ""
    return CursorAgentError(
        stripped if stripped in _KNOWN_CONNECT_ERROR_CODES else "unknown",
        CURSOR_AGENT_UPSTREAM_ERROR_MESSAGE,
    )


def _agent_run_url(base_url: str | None) -> str:
    return f"{(base_url or CURSOR_API_BASE_URL).rstrip('/')}{CURSOR_AGENT_RUN_PATH}"


def _cursor_request_cookie(token: str) -> str:
    """Derive the documented ``CursorCookie`` value of the reference opener."""
    return "CursorCookie=Cookie-" + token[:15]


def _agent_run_headers(access_token: str, client_version: str) -> dict[str, str]:
    """Connect streaming request headers, mirroring the reference opener."""
    token = access_token.strip()
    return {
        "Content-Type": CURSOR_AGENT_CONTENT_TYPE,
        "Connect-Protocol-Version": CURSOR_AGENT_CONNECT_PROTOCOL_VERSION,
        "TE": "trailers",
        "Authorization": f"Bearer {token}",
        "X-Ghost-Mode": "true",
        "X-Cursor-Client-Version": client_version.strip(),
        "X-Cursor-Client-Type": CURSOR_AGENT_CLIENT_TYPE,
        "X-Cursor-Streaming": "true",
        # Only gzip is advertised because only gzip decompression is
        # implemented; the Connect contract then lets the server send gzip
        # or plain frames, never brotli this module cannot decode.
        "Connect-Accept-Encoding": "gzip",
        "User-Agent": CURSOR_AGENT_USER_AGENT,
        "Cookie": _cursor_request_cookie(token),
    }


def _log_failure(code: str) -> None:
    logger.warning("Cursor Agent v1 run failed request_id=%s code=%s", get_request_id(), code)


async def stream_agent_run(
    access_token: str,
    *,
    model: str,
    user_text: str,
    conversation_id: str,
    client_version: str,
    route: ResolvedUpstreamRoute | None = None,
    allow_direct_egress: bool = False,
    base_url: str | None = None,
    native_egress_client: NativeEgressClient | None = None,
    timeout_seconds: float = CURSOR_AGENT_TIMEOUT_SECONDS,
    idle_timeout_seconds: float = CURSOR_AGENT_FRAME_IDLE_TIMEOUT_SECONDS,
) -> AsyncGenerator[CursorAgentEvent, None]:
    """Yield the text and terminal events of one Cursor Agent v1 text run.

    Validation, encoding and dispatch happen on the first iteration; every
    failure mode raises :class:`CursorAgentError` (or
    :class:`CursorAgentCapabilityError` when no HTTP/2 transport exists) and
    always closes the upstream response, including on consumer cancellation
    or early exit. Like the sibling Cursor clients, direct egress requires
    ``allow_direct_egress=True``; a resolved ``route`` carries the proxy
    endpoint. The transport is native egress only — the response head must
    report HTTP/2 — because no other project transport negotiates HTTP/2.
    """
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="Cursor Agent v1 run",
    )
    if not access_token.strip():
        raise ValueError("Cursor Agent v1 run requires an access token")
    if not client_version.strip():
        raise ValueError("Cursor Agent v1 run requires a client version")
    if timeout_seconds <= 0 or idle_timeout_seconds <= 0:
        raise ValueError("Cursor Agent v1 run timeouts must be positive")
    framed = frame_connect(encode_agent_run_request(user_text=user_text, model=model, conversation_id=conversation_id))

    client = native_egress_client if native_egress_client is not None else discover_native_egress_client()
    if client is None:
        _log_failure(CURSOR_AGENT_CAPABILITY_ERROR_CODE)
        raise CursorAgentCapabilityError(CURSOR_AGENT_CAPABILITY_ERROR_CODE, CURSOR_AGENT_CAPABILITY_BLOCKER_MESSAGE)
    request = NativeEgressRequest(
        method="POST",
        url=_agent_run_url(base_url),
        headers=_agent_run_headers(access_token, client_version),
        body=framed,
        timeout_seconds=timeout_seconds,
        proxy_url=route.endpoint.proxy_url if route is not None else None,
    )
    try:
        response = await client.request(request)
    except NativeEgressUnavailable:
        _log_failure(CURSOR_AGENT_CAPABILITY_ERROR_CODE)
        raise CursorAgentCapabilityError(
            CURSOR_AGENT_CAPABILITY_ERROR_CODE, CURSOR_AGENT_CAPABILITY_BLOCKER_MESSAGE
        ) from None
    except NativeEgressError as exc:
        # Exception text can embed the proxy URL and its credentials; log the
        # type only and re-raise unchained (mirrors the Cursor client family).
        logger.warning(
            "Cursor Agent v1 run transport failure request_id=%s exception_type=%s",
            get_request_id(),
            type(exc).__name__,
        )
        raise CursorAgentError(CURSOR_AGENT_TRANSPORT_ERROR_CODE, CURSOR_AGENT_TRANSPORT_ERROR_MESSAGE) from None

    try:
        if response.status != 200:
            _log_failure(f"http_{response.status}")
            raise CursorAgentError(
                f"http_{response.status}",
                "Cursor Agent v1 run failed with an upstream HTTP error",
                response.status,
            )
        if not str(response.http_version).startswith("HTTP/2"):
            _log_failure(CURSOR_AGENT_CAPABILITY_ERROR_CODE)
            raise CursorAgentCapabilityError(CURSOR_AGENT_CAPABILITY_ERROR_CODE, CURSOR_AGENT_HTTP2_REQUIRED_MESSAGE)
        turn_ended = False
        total_bytes = 0
        buffer = bytearray()
        chunks = response.iter_bytes()
        while True:
            try:
                chunk = await asyncio.wait_for(chunks.__anext__(), timeout=idle_timeout_seconds)
            except StopAsyncIteration:
                _log_failure(CURSOR_AGENT_STREAM_TRUNCATED_CODE)
                raise CursorAgentError(
                    CURSOR_AGENT_STREAM_TRUNCATED_CODE, CURSOR_AGENT_TRUNCATED_STREAM_MESSAGE
                ) from None
            except TimeoutError as exc:
                _log_failure(CURSOR_AGENT_IDLE_TIMEOUT_CODE)
                raise CursorAgentError(CURSOR_AGENT_IDLE_TIMEOUT_CODE, CURSOR_AGENT_IDLE_TIMEOUT_MESSAGE) from exc
            total_bytes += len(chunk)
            if total_bytes > CURSOR_AGENT_MAX_STREAM_BYTES:
                _log_failure(CURSOR_AGENT_STREAM_LIMIT_CODE)
                raise CursorAgentError(CURSOR_AGENT_STREAM_LIMIT_CODE, CURSOR_AGENT_STREAM_LIMIT_MESSAGE)
            buffer += chunk
            while True:
                parsed = parse_connect_frame(buffer)
                if parsed is None:
                    break
                flags, payload, consumed = parsed
                del buffer[:consumed]
                if flags & _CONNECT_COMPRESSION_FLAG:
                    payload = _decompress_frame_payload(payload)
                if flags & _CONNECT_END_STREAM_FLAG:
                    trailer_error = end_stream_error(payload)
                    if trailer_error is not None:
                        _log_failure(trailer_error.code)
                        raise trailer_error
                    if not turn_ended:
                        _log_failure(CURSOR_AGENT_INVALID_RESPONSE_CODE)
                        raise CursorAgentError(CURSOR_AGENT_INVALID_RESPONSE_CODE, CURSOR_AGENT_EARLY_END_MESSAGE)
                    return
                for event in decode_agent_server_message(payload):
                    if event.kind == "turn_ended":
                        turn_ended = True
                    yield event
    finally:
        cancellation = await _await_cleanup_deferring_cancellation(response.aclose())
        if cancellation is not None:
            raise cancellation
