"""Bounded Connect framing for Cursor Agent v1.

Adapted from enderzcx/cursor-agent2api revision
50b6a160fbc7bdb94330c3fc2b85292e9bd87616 (MIT); see app/third_party/cursor_agent_v1.
"""

from __future__ import annotations

import json
import zlib
from dataclasses import dataclass
from typing import Final

CONNECT_COMPRESSION_FLAG: Final = 0x01
CONNECT_END_STREAM_FLAG: Final = 0x02
CONNECT_ALLOWED_FLAGS: Final = CONNECT_COMPRESSION_FLAG | CONNECT_END_STREAM_FLAG
CONNECT_HEADER_SIZE: Final = 5
CONNECT_MAX_PAYLOAD_BYTES: Final = 16 * 1024 * 1024
_CONNECT_MAX_FRAME_BYTES: Final = CONNECT_HEADER_SIZE + CONNECT_MAX_PAYLOAD_BYTES
_CONNECT_CODES: Final = frozenset(
    {
        "canceled",
        "unknown",
        "invalid_argument",
        "deadline_exceeded",
        "not_found",
        "already_exists",
        "permission_denied",
        "resource_exhausted",
        "failed_precondition",
        "aborted",
        "out_of_range",
        "unimplemented",
        "internal",
        "unavailable",
        "data_loss",
        "unauthenticated",
    }
)


class ConnectProtocolError(ValueError):
    """A fixed, credential-safe Connect protocol failure."""


class ConnectEndStreamError(ConnectProtocolError):
    def __init__(self, code: str) -> None:
        super().__init__("Cursor Agent v1 stream ended with an upstream error")
        self.code = code


@dataclass(frozen=True, slots=True)
class ConnectFrame:
    flags: int
    payload: bytes

    @property
    def is_end_stream(self) -> bool:
        return bool(self.flags & CONNECT_END_STREAM_FLAG)


def frame_connect(payload: bytes, *, flags: int = 0) -> bytes:
    if flags & ~CONNECT_ALLOWED_FLAGS:
        raise ConnectProtocolError("Cursor Agent v1 Connect flags are unsupported")
    if len(payload) > CONNECT_MAX_PAYLOAD_BYTES:
        raise ConnectProtocolError("Cursor Agent v1 Connect payload exceeds the 16 MiB limit")
    return bytes((flags,)) + len(payload).to_bytes(4, "big") + payload


def decode_connect_payload(frame: ConnectFrame) -> bytes:
    if not frame.flags & CONNECT_COMPRESSION_FLAG:
        return frame.payload
    decoder = zlib.decompressobj(wbits=31)
    try:
        payload = decoder.decompress(frame.payload, CONNECT_MAX_PAYLOAD_BYTES + 1)
        if len(payload) > CONNECT_MAX_PAYLOAD_BYTES or decoder.unconsumed_tail:
            raise ConnectProtocolError("Cursor Agent v1 decompressed payload exceeds the 16 MiB limit")
        payload += decoder.flush()
        if len(payload) > CONNECT_MAX_PAYLOAD_BYTES:
            raise ConnectProtocolError("Cursor Agent v1 decompressed payload exceeds the 16 MiB limit")
        if not decoder.eof or decoder.unused_data:
            raise ConnectProtocolError("Cursor Agent v1 gzip payload is invalid")
    except zlib.error:
        raise ConnectProtocolError("Cursor Agent v1 gzip payload is invalid") from None
    return payload


def parse_connect_end_stream(payload: bytes) -> None:
    if not payload:
        return
    try:
        document = json.loads(payload, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        raise ConnectProtocolError("Cursor Agent v1 EndStream payload is invalid") from None
    if not isinstance(document, dict):
        raise ConnectProtocolError("Cursor Agent v1 EndStream payload is invalid")
    error = document.get("error")
    if error is None:
        return
    if not isinstance(error, dict):
        raise ConnectProtocolError("Cursor Agent v1 EndStream payload is invalid")
    code = error.get("code")
    if not isinstance(code, str) or code not in _CONNECT_CODES:
        code = "unknown"
    raise ConnectEndStreamError(code)


class ConnectDecoder:
    def __init__(self) -> None:
        self._buffer = bytearray()
        self._ended = False

    def feed(self, data: bytes) -> list[ConnectFrame]:
        if self._ended and data:
            raise ConnectProtocolError("Cursor Agent v1 received data after EndStream")
        if len(data) > _CONNECT_MAX_FRAME_BYTES:
            raise ConnectProtocolError("Cursor Agent v1 input chunk exceeds the frame limit")
        self._buffer.extend(data)
        frames: list[ConnectFrame] = []
        while len(self._buffer) >= CONNECT_HEADER_SIZE:
            flags = self._buffer[0]
            if flags & ~CONNECT_ALLOWED_FLAGS:
                raise ConnectProtocolError("Cursor Agent v1 Connect flags are unsupported")
            length = int.from_bytes(self._buffer[1:CONNECT_HEADER_SIZE], "big")
            if length > CONNECT_MAX_PAYLOAD_BYTES:
                raise ConnectProtocolError("Cursor Agent v1 Connect payload exceeds the 16 MiB limit")
            total = CONNECT_HEADER_SIZE + length
            if len(self._buffer) < total:
                break
            frame = ConnectFrame(flags, bytes(self._buffer[CONNECT_HEADER_SIZE:total]))
            del self._buffer[:total]
            frames.append(frame)
            if frame.is_end_stream:
                self._ended = True
                if self._buffer:
                    raise ConnectProtocolError("Cursor Agent v1 received data after EndStream")
                break
        return frames

    def finish(self, *, allow_unterminated: bool = False) -> None:
        if self._buffer or (not allow_unterminated and not self._ended):
            raise ConnectProtocolError("Cursor Agent v1 stream ended before a complete EndStream frame")


def _reject_json_constant(_value: str) -> None:
    raise ValueError("non-finite JSON number")
