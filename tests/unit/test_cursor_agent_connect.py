import gzip
import json

import pytest

from app.core.clients.cursor_agent_v1.connect import (
    CONNECT_END_STREAM_FLAG,
    CONNECT_HEADER_SIZE,
    CONNECT_MAX_PAYLOAD_BYTES,
    ConnectDecoder,
    ConnectEndStreamError,
    ConnectFrame,
    ConnectProtocolError,
    decode_connect_payload,
    frame_connect,
    parse_connect_end_stream,
)


def test_frame_round_trip_and_fragmentation() -> None:
    encoded = frame_connect(b"abc")
    assert encoded == b"\x00\x00\x00\x00\x03abc"
    decoder = ConnectDecoder()
    frames = [frame for byte in encoded for frame in decoder.feed(bytes((byte,)))]
    assert frames == [ConnectFrame(0, b"abc")]
    with pytest.raises(ConnectProtocolError, match="before a complete EndStream"):
        decoder.finish()


def test_multiple_frames_in_one_chunk_and_clean_finish() -> None:
    decoder = ConnectDecoder()
    encoded = frame_connect(b"first") + frame_connect(b"second") + frame_connect(b"", flags=CONNECT_END_STREAM_FLAG)
    frames = decoder.feed(encoded)
    assert [(frame.flags, frame.payload) for frame in frames] == [(0, b"first"), (0, b"second"), (2, b"")]
    decoder.finish()
    with pytest.raises(ConnectProtocolError, match="after EndStream"):
        decoder.feed(b"later")


def test_end_stream_rejects_trailing_bytes_in_same_chunk() -> None:
    decoder = ConnectDecoder()
    with pytest.raises(ConnectProtocolError, match="after EndStream"):
        decoder.feed(frame_connect(b"", flags=CONNECT_END_STREAM_FLAG) + b"later")


def test_outbound_and_inbound_limits() -> None:
    with pytest.raises(ConnectProtocolError, match="16 MiB"):
        frame_connect(b"x" * (CONNECT_MAX_PAYLOAD_BYTES + 1))
    decoder = ConnectDecoder()
    oversized_header = b"\x00" + (CONNECT_MAX_PAYLOAD_BYTES + 1).to_bytes(4, "big")
    with pytest.raises(ConnectProtocolError, match="16 MiB"):
        decoder.feed(oversized_header)
    with pytest.raises(ConnectProtocolError, match="input chunk"):
        decoder.feed(b"x" * (CONNECT_MAX_PAYLOAD_BYTES + CONNECT_HEADER_SIZE + 1))


def test_reserved_flags_fail_before_payload() -> None:
    decoder = ConnectDecoder()
    with pytest.raises(ConnectProtocolError, match="flags"):
        decoder.feed(b"\x80\x00\x00\x00\x00")
    with pytest.raises(ConnectProtocolError, match="flags"):
        frame_connect(b"", flags=0x80)


def test_gzip_round_trip() -> None:
    frame = ConnectFrame(1, gzip.compress(b"payload"))
    assert decode_connect_payload(frame) == b"payload"


def test_gzip_rejects_expansion_and_malformed_streams() -> None:
    frame = ConnectFrame(1, gzip.compress(b"x" * (CONNECT_MAX_PAYLOAD_BYTES + 1)))
    with pytest.raises(ConnectProtocolError, match="decompressed payload"):
        decode_connect_payload(frame)
    with pytest.raises(ConnectProtocolError, match="gzip payload is invalid"):
        decode_connect_payload(ConnectFrame(1, b"not-gzip"))
    with pytest.raises(ConnectProtocolError, match="gzip payload is invalid"):
        decode_connect_payload(ConnectFrame(1, gzip.compress(b"payload") + b"trailing"))


def test_end_stream_success_and_allowlisted_error_are_safe() -> None:
    parse_connect_end_stream(b"")
    parse_connect_end_stream(b"{}")
    payload = json.dumps({"error": {"code": "unauthenticated", "message": "secret-token"}}).encode()
    with pytest.raises(ConnectEndStreamError, match="upstream error") as exc:
        raise ConnectEndStreamError("unauthenticated")
    assert exc.value.code == "unauthenticated"
    with pytest.raises(ConnectEndStreamError) as upstream:
        parse_connect_end_stream(payload)
    assert upstream.value.code == "unauthenticated"
    assert "secret-token" not in str(upstream.value)


def test_unknown_error_code_and_invalid_terminal_json() -> None:
    with pytest.raises(ConnectEndStreamError) as exc:
        parse_connect_end_stream(b'{"error":{"code":"other","message":"secret"}}')
    assert exc.value.code == "unknown"
    for payload in (b"not-json", b"[]", b'{"error":[]}', b'{"error":{"code":NaN}}'):
        with pytest.raises(ConnectProtocolError, match="EndStream payload is invalid"):
            parse_connect_end_stream(payload)
