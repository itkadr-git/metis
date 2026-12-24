"""Unit coverage for the Grok subscription serving client.

Focus: deterministic fake-HTTP/fake-SSE behavior of the Grok CLI chat-proxy
relay -- pinned CLI identity headers, unsupported-field stripping, event and
usage preservation, bounded streaming (idle gap, event size, stream size),
distinct 401/403/402/426/429 mappings, mid-stream drops that never invent
terminal events, and credential-safe transport errors on the direct and
routed egress paths.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from copy import deepcopy
from typing import Any, cast

import aiohttp
import pytest
from aiohttp_socks import ProxyError

import app.core.clients.grok as grok_module
from app.core.clients.codex import CodexTransportError
from app.core.clients.grok import (
    GROK_CLI_CHAT_PROXY_BASE_URL,
    GROK_CLI_CLIENT_IDENTIFIER,
    GROK_CLI_CLIENT_VERSION,
    GROK_CLI_TOKEN_AUTH,
    GROK_CLI_USER_AGENT,
    GROK_RESPONSES_PATH,
    GROK_STREAM_TRUNCATED_MESSAGE,
    GROK_TERMINAL_EVENT_TYPES,
    GROK_TRANSPORT_ERROR_MESSAGE,
    GROK_UNSUPPORTED_REQUEST_FIELDS,
    GrokStreamError,
    GrokStreamEvent,
    GrokUpstreamError,
    build_grok_request_headers,
    grok_usage_from_event,
    list_grok_models,
    stream_grok_response,
    strip_unsupported_grok_request_fields,
)
from app.core.clients.stream_errors import StreamEventTooLargeError, StreamIdleTimeoutError
from app.core.upstream_proxy import ResolvedProxyEndpoint, ResolvedUpstreamRoute

pytestmark = pytest.mark.unit

ROUTE = ResolvedUpstreamRoute(
    mode="account_bound",
    pool_id="pool_grok",
    endpoint=ResolvedProxyEndpoint("ep_grok", "socks5", "proxy.test", 1080),
)
SSE_HEADERS = {"Content-Type": "text/event-stream"}


# -- fakes ---------------------------------------------------------------------


class _FakeContent:
    def __init__(self, chunks: list[bytes], *, error_after: BaseException | None = None) -> None:
        self._chunks = list(chunks)
        self._error_after = error_after

    def iter_chunked(self, _size: int) -> AsyncIterator[bytes]:
        return self._iter()

    async def _iter(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk
        if self._error_after is not None:
            raise self._error_after

    async def read(self, _size: int = -1) -> bytes:
        return b"".join(self._chunks)


class _HangingContent:
    """Never delivers a chunk; proves the idle gap bound fires."""

    def iter_chunked(self, _size: int) -> AsyncIterator[bytes]:
        return self._iter()

    async def _iter(self) -> AsyncIterator[bytes]:
        await asyncio.sleep(30)
        yield b""


class _FakeResponse:
    def __init__(
        self,
        *,
        status: int,
        headers: dict[str, str] | None = None,
        chunks: list[bytes] | None = None,
        hanging: bool = False,
        error_after: BaseException | None = None,
    ) -> None:
        self.status = status
        self.headers = headers or {}
        self.content: Any = _HangingContent() if hanging else _FakeContent(chunks or [], error_after=error_after)
        self.released = 0

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        del exc_type, exc, tb
        self.released += 1
        return False

    async def release(self) -> None:
        self.released += 1


class _FakeSession:
    def __init__(self, *, response: _FakeResponse | None = None, error: BaseException | None = None) -> None:
        self._response = response
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"url": url, **kwargs})
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        return self.post(url, **kwargs)


class _SessionLease:
    def __init__(self, session: _FakeSession) -> None:
        self._session = session
        self.released = 0

    def __call__(self, _session: Any = None) -> _SessionLease:
        return self

    async def __aenter__(self) -> _FakeSession:
        return self._session

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        del exc_type, exc, tb
        self.released += 1
        return False


class _FakeCodexClient:
    def __init__(self, *, response: _FakeResponse | None = None, error: BaseException | None = None) -> None:
        self._response = response
        self._error = error
        self.calls: list[dict[str, Any]] = []
        self.closed = 0

    async def request(self, method: str, url: str, *, route: Any, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"method": method, "url": url, "route": route, **kwargs})
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response

    async def close(self) -> None:
        self.closed += 1


def _install_session(monkeypatch: pytest.MonkeyPatch, session: _FakeSession) -> _SessionLease:
    lease = _SessionLease(session)
    monkeypatch.setattr(grok_module, "lease_http_session", lease)
    return lease


# -- helpers -------------------------------------------------------------------


def _payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": "grok-code-fast-1",
        "input": "Reply exactly: OK",
        "stream": True,
        "previous_response_id": "resp_old",
        "stream_options": {"include_usage": True},
        "safety_identifier": "client-1",
        "prompt_cache_retention": "24h",
    }
    payload.update(overrides)
    return payload


def _frame(event_type: str | None, payload: dict[str, Any]) -> bytes:
    data = json.dumps(payload, separators=(",", ":"))
    if event_type:
        return f"event: {event_type}\ndata: {data}\n\n".encode("utf-8")
    return f"data: {data}\n\n".encode("utf-8")


def _completed_frame() -> bytes:
    return _frame(
        "response.completed",
        {
            "type": "response.completed",
            "response": {
                "id": "resp_grok_1",
                "usage": {"input_tokens": 12, "output_tokens": 3, "total_tokens": 15},
            },
        },
    )


def _sse_response(chunks: list[bytes]) -> _FakeResponse:
    return _FakeResponse(status=200, headers=SSE_HEADERS, chunks=chunks)


async def _collect(generator: Any, *, close: bool = True) -> list[GrokStreamEvent]:
    events = [event async for event in generator]
    if close:
        await generator.aclose()
    return events


# -- egress guard and request validation ---------------------------------------


async def test_stream_requires_access_token_before_any_io() -> None:
    generator = stream_grok_response(_payload(), access_token="")
    with pytest.raises(GrokUpstreamError) as exc_info:
        await anext(generator)
    assert exc_info.value.code == "invalid_request"
    assert exc_info.value.message == "Grok response streaming requires an access token"


async def test_stream_requires_route_or_direct_egress_opt_in() -> None:
    # The guard raises before any network I/O, so no session is even installed.
    generator = stream_grok_response(_payload(), access_token="tok")
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await anext(generator)


# -- payload strip and identity headers -----------------------------------------


def test_strip_unsupported_fields_removes_only_those_keys() -> None:
    payload = _payload()
    body = strip_unsupported_grok_request_fields(payload)
    for field in GROK_UNSUPPORTED_REQUEST_FIELDS:
        assert field not in body
    assert body["model"] == "grok-code-fast-1"
    assert body["input"] == "Reply exactly: OK"
    assert body["stream"] is True
    # The caller's payload is never mutated.
    assert payload["previous_response_id"] == "resp_old"
    assert payload["prompt_cache_retention"] == "24h"


def test_strip_helper_accepts_absent_fields_and_rejects_non_objects() -> None:
    assert strip_unsupported_grok_request_fields({"model": "grok"}) == {"model": "grok"}
    with pytest.raises(ValueError, match="JSON object"):
        strip_unsupported_grok_request_fields(cast(Any, ["not", "an", "object"]))


CATALOG_TOKEN = "synthetic-test-bearer"
CATALOG_URL = "https://cli-chat-proxy.grok.com/v1/models"
CATALOG_OK = b'{"models":["grok-test"]}'


def _catalog_session(monkeypatch: pytest.MonkeyPatch, *chunks: bytes) -> _FakeSession:
    session = _FakeSession(response=_FakeResponse(status=200, chunks=list(chunks)))
    _install_session(monkeypatch, session)
    return session


async def test_list_models_reads_both_arrays_and_deduplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    body = json.dumps(
        {
            "data": [
                {
                    "id": "entry-key",
                    "model": " grok-test-z ",
                    "name": "Synthetic Model Z",
                    "api_backend": "responses",
                    "context_window": 500000,
                    "max_completion_tokens": 1000000,
                    "reasoning_efforts": [{"value": "high"}, {"id": "xhigh"}, "high", "unknown"],
                },
                {"id": "ignored-chat-model", "api_backend": "chat"},
                {"id": "grok-imagine-test", "api_backend": "responses"},
                {"id": "grok-other", "output_modalities": ["image"]},
                {"id": "a/unsafe"},
                {"id": "grok..unsafe"},
            ],
            "models": ["grok-test-z", {"model": " ", "id": "grok-test-a"}],
            "error": None,
        }
    ).encode()
    session = _catalog_session(monkeypatch, body[:25], body[25:])

    models = await list_grok_models(access_token=CATALOG_TOKEN, allow_direct_egress=True, session=cast(Any, session))

    assert models == [
        grok_module.GrokModelInfo("grok-test-a", "grok-test-a"),
        grok_module.GrokModelInfo("grok-test-z", "Synthetic Model Z", 500000, 1000000, ("high", "xhigh")),
    ]
    assert session.calls == [
        {
            "url": CATALOG_URL,
            "headers": {
                "Authorization": f"Bearer {CATALOG_TOKEN}",
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
            "timeout": aiohttp.ClientTimeout(total=15),
            "allow_redirects": False,
            "auto_decompress": False,
            "raise_for_status": False,
        }
    ]


async def test_list_models_routes_and_releases_without_closing_borrowed_client(monkeypatch: pytest.MonkeyPatch) -> None:
    direct = _catalog_session(monkeypatch, CATALOG_OK)
    resp = _FakeResponse(status=200, chunks=[b'["grok-test"]'])
    client = _FakeCodexClient(response=resp)

    models = await list_grok_models(
        access_token=CATALOG_TOKEN, route=ROUTE, allow_direct_egress=True, codex_client=cast(Any, client)
    )

    assert [model.model for model in models] == ["grok-test"]
    assert not direct.calls
    assert len(client.calls) == 1
    call = client.calls[0]
    assert (call["method"], call["url"], call["route"]) == ("GET", CATALOG_URL, ROUTE)
    assert call["allow_redirects"] is call["buffer_response"] is call["auto_decompress"] is False
    assert resp.released == 1
    assert client.closed == 0


@pytest.mark.parametrize("status,code", [(302, "http_302"), (401, "invalid_credentials"), (429, "rate_limited")])
async def test_list_models_rejects_http_errors_before_reading(
    monkeypatch: pytest.MonkeyPatch, status: int, code: str
) -> None:
    resp = _FakeResponse(
        status=status, headers={"Location": "https://elsewhere.invalid/"}, error_after=AssertionError("body was read")
    )
    client = _FakeCodexClient(response=resp)
    monkeypatch.setattr(grok_module, "create_codex_session", object)
    monkeypatch.setattr(grok_module, "CodexClient", lambda _session: client)

    with pytest.raises(GrokUpstreamError) as err:
        await list_grok_models(access_token=CATALOG_TOKEN, route=ROUTE)

    assert (err.value.status_code, err.value.code) == (status, code)
    assert len(client.calls) == resp.released == client.closed == 1


@pytest.mark.parametrize(
    "token,direct,code",
    [("", True, "invalid_request"), ("bad\r\n", True, "invalid_request"), (CATALOG_TOKEN, False, "transport_error")],
)
async def test_list_models_requires_token_and_egress_permission(
    monkeypatch: pytest.MonkeyPatch, token: str, direct: bool, code: str
) -> None:
    session = _catalog_session(monkeypatch, CATALOG_OK)
    with pytest.raises(GrokUpstreamError) as err:
        await list_grok_models(access_token=token, allow_direct_egress=direct)
    assert err.value.code == code
    assert not session.calls


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"null",
        b"{}",
        b'{"data":[]}',
        b'{"data":[],"models":null}',
        b'{"models":[null,"grok-test"]}',
        b'{"error":{"message":"internal-body-marker"},"models":["grok-test"]}',
        b'{"errors":["internal-body-marker"],"models":["grok-test"]}',
        b'{"error":{},"error":null,"models":["grok-test"]}',
        b'{"data":[{"id":"grok-video-test"}]}',
        b'{"models":["grok-test"],"count":NaN}',
        b'{"models":["\xff"]}',
        b'{"models":["internal-body-marker"]',
        json.dumps({"models": [{"id": "grok-test", "name": CATALOG_TOKEN}]}).encode(),
    ],
)
async def test_list_models_rejects_empty_or_invalid_catalog(monkeypatch: pytest.MonkeyPatch, body: bytes) -> None:
    _catalog_session(monkeypatch, body)
    with pytest.raises(GrokUpstreamError) as err:
        await list_grok_models(access_token=CATALOG_TOKEN, allow_direct_egress=True)
    assert (err.value.status_code, err.value.code) == (200, "invalid_response")
    assert "internal-body-marker" not in str(err.value)
    assert CATALOG_TOKEN not in str(err.value)


async def test_list_models_optional_fields_and_row_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(grok_module, "_GROK_CATALOG_MAX_ROWS", 3)
    entry = {
        "id": "grok-test",
        "name": "long" * 1000,
        "display_name": "bad\rlabel",
        "context_window": True,
        "max_completion_tokens": 2**40,
        "reasoning_efforts": ["unknown", {"value": "high"}, {"value": "high"}],
    }
    body = {"data": [entry, "grok-test"], "models": ["grok-test"]}
    _catalog_session(monkeypatch, json.dumps(body).encode())
    assert await list_grok_models(access_token=CATALOG_TOKEN, allow_direct_egress=True) == [
        grok_module.GrokModelInfo("grok-test", "grok-test", reasoning_efforts=("high",))
    ]

    body["models"].append("grok-test")
    _catalog_session(monkeypatch, json.dumps(body).encode())
    with pytest.raises(GrokUpstreamError, match="response is invalid"):
        await list_grok_models(access_token=CATALOG_TOKEN, allow_direct_egress=True)


async def test_list_models_bounds_actual_body_and_stops_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(grok_module, "_GROK_CATALOG_MAX_BYTES", len(CATALOG_OK))
    _catalog_session(monkeypatch, CATALOG_OK)
    assert len(await list_grok_models(access_token=CATALOG_TOKEN, allow_direct_egress=True)) == 1

    resp = _FakeResponse(
        status=200,
        headers={"Content-Length": str(len(CATALOG_OK))},
        chunks=[CATALOG_OK, b" "],
        error_after=AssertionError("continued past the cap"),
    )
    _install_session(monkeypatch, _FakeSession(response=resp))
    with pytest.raises(GrokUpstreamError, match="response is invalid"):
        await list_grok_models(access_token=CATALOG_TOKEN, allow_direct_egress=True)
    assert resp.released == 1


@pytest.mark.parametrize("hang", [False, True])
async def test_list_models_sanitizes_body_transport_errors_and_times_out(
    monkeypatch: pytest.MonkeyPatch, hang: bool
) -> None:
    monkeypatch.setattr(grok_module, "_GROK_CATALOG_TIMEOUT_SECONDS", 0.01)
    resp = _FakeResponse(status=200, hanging=hang, error_after=aiohttp.ClientPayloadError(CATALOG_TOKEN))
    session = _FakeSession(response=resp)
    lease = _install_session(monkeypatch, session)
    with pytest.raises(GrokUpstreamError, match=GROK_TRANSPORT_ERROR_MESSAGE) as err:
        await list_grok_models(access_token=CATALOG_TOKEN, allow_direct_egress=True)
    assert err.value.__context__ is None
    assert CATALOG_TOKEN not in str(err.value)
    assert resp.released == lease.released == 1


async def test_list_models_route_failure_never_falls_back_to_direct(monkeypatch: pytest.MonkeyPatch) -> None:
    direct = _catalog_session(monkeypatch, CATALOG_OK)
    client = _FakeCodexClient(error=RuntimeError(CATALOG_TOKEN))
    with pytest.raises(GrokUpstreamError, match=GROK_TRANSPORT_ERROR_MESSAGE) as err:
        await list_grok_models(
            access_token=CATALOG_TOKEN, route=ROUTE, allow_direct_egress=True, codex_client=cast(Any, client)
        )
    assert err.value.__context__ is None
    assert len(client.calls) == 1
    assert client.closed == 0
    assert not direct.calls


async def test_list_models_rejects_encoded_bodies_without_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    resp = _FakeResponse(status=200, headers={"Content-Encoding": "gzip"}, error_after=AssertionError("body was read"))
    _install_session(monkeypatch, _FakeSession(response=resp))
    with pytest.raises(GrokUpstreamError, match="response is invalid"):
        await list_grok_models(access_token=CATALOG_TOKEN, allow_direct_egress=True)
    assert resp.released == 1


async def test_direct_stream_posts_stripped_body_with_cli_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _FakeSession(
        response=_sse_response([_frame("response.created", {"type": "response.created"}), _completed_frame()])
    )
    lease = _install_session(monkeypatch, session)

    events = await _collect(stream_grok_response(_payload(), access_token="grok-token", allow_direct_egress=True))

    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["url"] == f"{GROK_CLI_CHAT_PROXY_BASE_URL}{GROK_RESPONSES_PATH}"
    body = call["json"]
    assert "previous_response_id" not in body
    assert "stream_options" not in body
    assert "safety_identifier" not in body
    assert "prompt_cache_retention" not in body
    assert body["model"] == "grok-code-fast-1"
    headers = call["headers"]
    assert headers["Authorization"] == "Bearer grok-token"
    assert headers["Accept"] == "text/event-stream"
    assert headers["Content-Type"] == "application/json"
    assert headers["X-XAI-Token-Auth"] == GROK_CLI_TOKEN_AUTH == "xai-grok-cli"
    assert headers["x-grok-client-version"] == GROK_CLI_CLIENT_VERSION
    assert headers["x-grok-client-identifier"] == GROK_CLI_CLIENT_IDENTIFIER == "grok-shell"
    assert headers["User-Agent"] == GROK_CLI_USER_AGENT
    assert lease.released == 1
    assert [event.event_type for event in events] == ["response.created", "response.completed"]


def test_build_grok_request_headers_attaches_request_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(grok_module, "get_request_id", lambda: "req-42")
    headers = build_grok_request_headers("tok")
    assert headers["x-request-id"] == "req-42"


async def test_stream_accepts_base_url_override(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_sse_response([_completed_frame()]))
    _install_session(monkeypatch, session)

    await _collect(
        stream_grok_response(
            _payload(),
            access_token="tok",
            base_url="https://chat-proxy.test/v1/",
            allow_direct_egress=True,
        )
    )

    assert session.calls[0]["url"] == f"https://chat-proxy.test/v1{GROK_RESPONSES_PATH}"


# -- event and usage preservation ------------------------------------------------


async def test_events_are_relayed_in_order_with_types(monkeypatch: pytest.MonkeyPatch) -> None:
    frames = [
        _frame("response.created", {"type": "response.created", "response": {"id": "resp_grok_1"}}),
        _frame("response.output_text.delta", {"type": "response.output_text.delta", "delta": "OK"}),
        _completed_frame(),
    ]
    session = _FakeSession(response=_sse_response(frames))
    _install_session(monkeypatch, session)

    events = await _collect(stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True))

    assert [event.event_type for event in events] == [
        "response.created",
        "response.output_text.delta",
        "response.completed",
    ]
    assert events[1].payload["delta"] == "OK"
    completed_response = events[2].payload["response"]
    assert isinstance(completed_response, dict)
    assert completed_response["id"] == "resp_grok_1"


async def test_keepalive_and_non_object_blocks_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = (
        b": keepalive\n\n"
        b'event: response.created\ndata: {"type": "response.created"}\n\n'
        b"data: [DONE]\n\n"
        b"event: ping\ndata: not-json\n\n" + _completed_frame()
    )
    session = _FakeSession(response=_sse_response([raw]))
    _install_session(monkeypatch, session)

    events = await _collect(stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True))

    assert [event.event_type for event in events] == ["response.created", "response.completed"]


async def test_framing_survives_split_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = _completed_frame()
    middle = len(frame) // 2
    chunks = [frame[:5], frame[5:middle], frame[middle:]]
    session = _FakeSession(response=_sse_response(chunks))
    _install_session(monkeypatch, session)

    events = await _collect(stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True))

    assert [event.event_type for event in events] == ["response.completed"]


async def test_crlf_framing_is_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = _completed_frame().replace(b"\n", b"\r\n")
    session = _FakeSession(response=_sse_response([frame]))
    _install_session(monkeypatch, session)

    events = await _collect(stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True))

    assert [event.event_type for event in events] == ["response.completed"]


def test_usage_is_extracted_from_completed_event() -> None:
    event = GrokStreamEvent(
        event_type="response.completed",
        payload={
            "type": "response.completed",
            "response": {"id": "r", "usage": {"input_tokens": 12, "total_tokens": 15}},
        },
    )
    usage = grok_usage_from_event(event.payload)
    assert usage is not None
    assert usage["input_tokens"] == 12
    assert usage["total_tokens"] == 15


def test_usage_helper_covers_toplevel_and_missing_shapes() -> None:
    assert grok_usage_from_event({"type": "response.output_text.delta", "delta": "x"}) is None
    assert grok_usage_from_event({"type": "usage", "usage": {"total_tokens": 7}}) == {"total_tokens": 7}
    assert grok_usage_from_event({"type": "response.failed", "response": {"error": "nope"}}) is None


# -- terminal events and mid-stream drops ----------------------------------------


@pytest.mark.parametrize("terminal", sorted(GROK_TERMINAL_EVENT_TYPES))
async def test_clean_end_after_terminal_event(monkeypatch: pytest.MonkeyPatch, terminal: str) -> None:
    frames = [_frame("response.created", {"type": "response.created"}), _frame(terminal, {"type": terminal})]
    session = _FakeSession(response=_sse_response(frames))
    _install_session(monkeypatch, session)

    events = await _collect(stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True))

    assert [event.event_type for event in events] == ["response.created", terminal]


async def test_midstream_eof_raises_truncated_without_terminal_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frames = [
        _frame("response.created", {"type": "response.created"}),
        _frame("response.output_text.delta", {"type": "response.output_text.delta", "delta": "O"}),
    ]
    session = _FakeSession(response=_sse_response(frames))
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True)
    with pytest.raises(GrokStreamError) as exc_info:
        await _collect(generator)
    assert exc_info.value.code == "stream_truncated"
    assert exc_info.value.message == GROK_STREAM_TRUNCATED_MESSAGE


async def test_midstream_read_error_maps_to_safe_transport_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    leaked = "https://user:secret@cli-chat-proxy.grok.com failed"
    frames = [_frame("response.created", {"type": "response.created"})]
    session = _FakeSession(
        response=_FakeResponse(
            status=200,
            headers=SSE_HEADERS,
            chunks=frames,
            error_after=aiohttp.ClientError(leaked),
        )
    )
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True)
    seen: list[GrokStreamEvent] = []
    with pytest.raises(GrokStreamError) as exc_info:
        async for event in generator:
            seen.append(event)
    await generator.aclose()
    assert exc_info.value.code == "transport_error"
    assert exc_info.value.message == GROK_TRANSPORT_ERROR_MESSAGE
    assert leaked not in str(exc_info.value)
    assert "secret" not in caplog.text
    assert "ClientError" in caplog.text
    # The relay never fabricated a terminal event for the dropped stream.
    assert [event.event_type for event in seen] == ["response.created"]


async def test_partial_trailing_block_is_not_relayed_as_an_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    completed = _completed_frame()
    partial = b'event: response.completed\ndata: {"type": "response.comp'  # cut mid-frame
    session = _FakeSession(response=_sse_response([completed[:10], partial]))
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True)
    with pytest.raises(GrokStreamError) as exc_info:
        await _collect(generator)
    assert exc_info.value.code == "stream_truncated"


# -- bounded streaming ------------------------------------------------------------


async def test_idle_gap_raises_stream_idle_timeout_error(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, headers=SSE_HEADERS, chunks=[], hanging=True))
    _install_session(monkeypatch, session)

    generator = stream_grok_response(
        _payload(), access_token="tok", allow_direct_egress=True, idle_timeout_seconds=0.05
    )
    with pytest.raises(StreamIdleTimeoutError):
        await _collect(generator)


async def test_oversized_event_raises_event_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    big_frame = _frame("response.output_text.delta", {"type": "response.output_text.delta", "delta": "x" * 128})
    session = _FakeSession(response=_sse_response([big_frame]))
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True, max_event_bytes=64)
    with pytest.raises(StreamEventTooLargeError):
        await _collect(generator)


async def test_stream_byte_cap_raises_event_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    frames = [
        _frame("response.created", {"type": "response.created"}),
        _frame("response.output_text.delta", {"type": "response.output_text.delta", "delta": "y" * 64}),
    ]
    session = _FakeSession(response=_sse_response(frames))
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True, max_stream_bytes=80)
    with pytest.raises(StreamEventTooLargeError):
        await _collect(generator)


# -- upstream status classification -----------------------------------------------


def _error_response(status: int, body: bytes) -> _FakeResponse:
    return _FakeResponse(status=status, headers={"Content-Type": "application/json"}, chunks=[body])


@pytest.mark.parametrize(
    ("status", "code", "message"),
    [
        (401, "invalid_credentials", "Grok credentials were rejected by the upstream"),
        (403, "credential_forbidden", "Grok credentials are not allowed for this request"),
        (402, "payment_required", "Grok credits are exhausted; a Grok subscription or credits are required"),
        (426, "client_version_outdated", "The pinned Grok CLI client version was rejected as outdated"),
    ],
)
async def test_status_rejections_map_to_fixed_errors(
    monkeypatch: pytest.MonkeyPatch, status: int, code: str, message: str
) -> None:
    session = _FakeSession(response=_error_response(status, b'{"error":"ignored upstream text"}'))
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True)
    with pytest.raises(GrokUpstreamError) as exc_info:
        await _collect(generator)
    assert exc_info.value.code == code
    assert exc_info.value.message == message
    assert exc_info.value.status_code == status


async def test_429_with_free_usage_marker_maps_to_free_usage_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = b'{"error":{"code":"subscription:free-usage-exhausted","message":"tokens (actual/limit): 1053503/1000000"}}'
    session = _FakeSession(response=_error_response(429, body))
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True)
    with pytest.raises(GrokUpstreamError) as exc_info:
        await _collect(generator)
    assert exc_info.value.code == "free_usage_exhausted"
    assert exc_info.value.message == "The Grok account free usage is exhausted"
    assert "1053503" not in str(exc_info.value)


async def test_generic_429_maps_to_rate_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_error_response(429, b'{"error":{"message":"Too many requests"}}'))
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True)
    with pytest.raises(GrokUpstreamError) as exc_info:
        await _collect(generator)
    assert exc_info.value.code == "rate_limited"
    assert exc_info.value.message == "The Grok upstream rate limit was hit"


async def test_unknown_status_keeps_status_code_and_generic_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _FakeSession(response=_error_response(500, b'{"error":"service detail"}'))
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True)
    with pytest.raises(GrokUpstreamError) as exc_info:
        await _collect(generator)
    assert exc_info.value.code == "http_500"
    assert exc_info.value.message == "Grok upstream request failed"
    assert "service detail" not in str(exc_info.value)


async def test_non_sse_200_rejected_as_invalid_response(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_error_response(200, b'{"id":"resp","choices":[]}'))
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True)
    with pytest.raises(GrokUpstreamError) as exc_info:
        await _collect(generator)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == "Grok upstream returned a non-SSE response"
    assert exc_info.value.status_code == 200


async def test_426_outdated_body_is_never_echoed(monkeypatch: pytest.MonkeyPatch) -> None:
    body = (
        b'{"error":"Your Grok CLI version (0.2.120) is outdated. '
        b'Please update to version 1.0.13 or later via grok update."}'
    )
    session = _FakeSession(response=_error_response(426, body))
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True)
    with pytest.raises(GrokUpstreamError) as exc_info:
        await _collect(generator)
    assert exc_info.value.code == "client_version_outdated"
    assert "0.2.120" not in str(exc_info.value)


async def test_error_response_body_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_error_response(401, b'{"error":"' + b"x" * (grok_module.GROK_ERROR_BODY_MAX_BYTES * 4) + b'"}')
    )
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True)
    with pytest.raises(GrokUpstreamError) as exc_info:
        await _collect(generator)
    assert exc_info.value.code == "invalid_credentials"


# -- direct transport failures -----------------------------------------------------


async def test_direct_transport_failure_maps_to_fixed_message(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    session = _FakeSession(error=ProxyError("socks5://user:pass@gateway:1080 failed"))
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True)
    with pytest.raises(GrokUpstreamError) as exc_info:
        await _collect(generator)
    assert exc_info.value.code == "transport_error"
    assert exc_info.value.message == GROK_TRANSPORT_ERROR_MESSAGE
    assert "user:pass@gateway" not in str(exc_info.value)
    assert "user:pass@gateway" not in caplog.text
    assert "ProxyError" in caplog.text


async def test_direct_response_context_exits_after_full_consume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _sse_response([_completed_frame()])
    session = _FakeSession(response=response)
    _install_session(monkeypatch, session)

    await _collect(stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True))

    assert response.released == 1


async def test_direct_response_context_exits_on_early_break(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frames = [_frame("response.created", {"type": "response.created"}), _completed_frame()]
    response = _sse_response(frames)
    session = _FakeSession(response=response)
    _install_session(monkeypatch, session)

    generator = stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True)
    async for _event in generator:
        break
    await generator.aclose()

    assert response.released == 1


# -- routed path -------------------------------------------------------------------


async def test_stream_via_route_posts_unbuffered_and_relays() -> None:
    response = _sse_response([_frame("response.created", {"type": "response.created"}), _completed_frame()])
    client = _FakeCodexClient(response=response)

    events = await _collect(
        stream_grok_response(_payload(), access_token="tok", route=ROUTE, codex_client=cast(Any, client))
    )

    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == f"{GROK_CLI_CHAT_PROXY_BASE_URL}{GROK_RESPONSES_PATH}"
    assert call["buffer_response"] is False
    assert "stream_options" not in call["json"]
    assert call["headers"]["X-XAI-Token-Auth"] == GROK_CLI_TOKEN_AUTH
    assert [event.event_type for event in events] == ["response.created", "response.completed"]
    assert client.closed == 0
    assert response.released == 1


@pytest.mark.parametrize("routed", [False, True], ids=["direct", "routed"])
async def test_stream_omits_only_unsupported_tool_schema_patterns(
    monkeypatch: pytest.MonkeyPatch, routed: bool
) -> None:
    pattern = r"^[\p{L}\p{N}\p{M}_. -]+$"
    literal = r"^\\p{L}$"

    def relaxed(value: Any) -> Any:
        if isinstance(value, list):
            return [relaxed(child) for child in value]
        if not isinstance(value, dict):
            return value
        if any(key in value for key in ("$ref", "$dynamicRef", "$recursiveRef")):
            return {}
        result = {
            key: value[key]
            for key in ("type", "title", "description", "enum", "const", "default", "examples")
            if key in value
        }
        if isinstance(value.get("properties"), dict):
            result["properties"] = {name: relaxed(child) for name, child in value["properties"].items()}
        return result

    name = {"type": "string", "pattern": pattern, "minLength": 1, "examples": [{"pattern": pattern}]}
    parameters = {
        "type": "object",
        "properties": {
            "name": name,
            "pattern": {"type": "string", "pattern": literal},
            "slug": {"type": "string", "pattern": "^[a-z-]+$"},
            "aliases": {"type": "array", "items": {"anyOf": [name, {"pattern": r"\P{N}"}]}},
            "negative": {"type": "string", "not": {"allOf": [name, {"pattern": "^bad$"}]}},
            "double": {"not": {"not": name}},
            "compatible": {"not": {"pattern": literal}},
            "ref_negative": {"not": {"$ref": "#/$defs/label"}},
            "ref_indirect": {"not": {"$ref": "#/definitions/alias"}},
            "ref_compatible": {"not": {"$ref": "#/$defs/safe"}},
            "ref_cycle": {"not": {"$ref": "#/$defs/cycle"}},
            "ref_dirty_cycle": {"not": {"$ref": "#/$defs/dirty_cycle"}},
            "ref_double": {"not": {"not": {"$ref": "#/$defs/label"}}},
            "ref_escaped": {"not": {"$ref": "#/$defs/a~1b~0c%20d"}},
            "nested_scope": {
                "$id": "https://example.org/nested",
                "$defs": {"x": name},
                "not": {"$ref": "#/$defs/x"},
            },
            "positive_ref": {"$ref": "#/$defs/label"},
            "draft7_ref": {"$ref": "#/$defs/safe", "type": "string"},
            "external_ref": {"$ref": "#/not/$defs/name"},
            "exclusive": {"oneOf": [{"type": "string", "pattern": pattern}, {"type": "string"}]},
            "patterned": {"type": "object", "patternProperties": {"^x$": name}, "additionalProperties": False},
            "tuple": {"type": "array", "prefixItems": [name], "items": False},
        },
        "not": {"$ref": "#/$defs/safe", "$defs": {"name": {"type": "string"}}},
        "$defs": {
            "label": name,
            "safe": {"pattern": literal},
            "cycle": {"properties": {"next": {"$ref": "#/$defs/cycle"}}},
            "dirty_cycle": {"allOf": [{"$ref": "#/$defs/dirty_cycle"}, {"$ref": "#/$defs/label"}]},
            "a/b~c d": name,
            "x": {"pattern": "^bad$"},
        },
        "definitions": {"alias": {"allOf": [{"$ref": "#/$defs/label"}]}},
        "required": ["name"],
    }
    tool = {"type": "function", "name": "CreateHostCard", "description": pattern, "parameters": parameters}
    payload = _payload(
        tools=[tool],
        tool_choice={"type": "function", "name": "CreateHostCard"},
        input=[
            {
                "type": "additional_tools",
                "role": "developer",
                "tools": [{"type": "namespace", "name": "hosts", "tools": [tool]}],
            },
            {
                "type": "tool_search_call",
                "call_id": "search_1",
                "execution": "client",
                "status": "completed",
                "arguments": {"query": "hosts"},
            },
            {
                "type": "tool_search_output",
                "call_id": "search_1",
                "execution": "client",
                "status": "completed",
                "tools": [tool],
            },
            {"type": "function_call", "call_id": "call_1", "name": "CreateHostCard", "arguments": '{"name":"Host"}'},
            {"type": "function_call_output", "call_id": "call_1", "output": json.dumps({"pattern": pattern})},
            {"role": "user", "content": [{"type": "input_text", "text": "Continue"}]},
        ],
    )
    payload.pop("previous_response_id")
    original = deepcopy(payload)
    expected = {key: value for key, value in deepcopy(payload).items() if key not in GROK_UNSUPPORTED_REQUEST_FIELDS}
    expected["tools"][0]["parameters"] = relaxed(expected["tools"][0]["parameters"])
    expected["input"][0]["tools"][0]["tools"][0]["parameters"] = relaxed(
        expected["input"][0]["tools"][0]["tools"][0]["parameters"]
    )
    expected["input"][2]["tools"][0]["parameters"] = relaxed(expected["input"][2]["tools"][0]["parameters"])

    response = _sse_response([_completed_frame()])
    if routed:
        client = _FakeCodexClient(response=response)
        events = await _collect(
            stream_grok_response(payload, access_token="tok", route=ROUTE, codex_client=cast(Any, client))
        )
        calls = client.calls
    else:
        session = _FakeSession(response=response)
        _install_session(monkeypatch, session)
        events = await _collect(stream_grok_response(payload, access_token="tok", allow_direct_egress=True))
        calls = session.calls

    assert len(calls) == 1
    assert calls[0]["json"] == expected
    properties = calls[0]["json"]["tools"][0]["parameters"]["properties"]
    assert properties["exclusive"] == {}
    assert properties["draft7_ref"] == {}
    assert properties["patterned"] == {"type": "object"}
    assert properties["tuple"] == {"type": "array"}
    assert properties["name"] == {"type": "string", "examples": [{"pattern": pattern}]}
    assert payload == original
    assert [event.event_type for event in events] == ["response.completed"]
    assert response.released == 1


async def test_route_transport_error_maps_to_fixed_message(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    client = _FakeCodexClient(error=CodexTransportError("proxy credential leak"))

    generator = stream_grok_response(_payload(), access_token="tok", route=ROUTE, codex_client=cast(Any, client))
    with pytest.raises(GrokUpstreamError) as exc_info:
        await _collect(generator)
    assert exc_info.value.code == "transport_error"
    assert exc_info.value.message == GROK_TRANSPORT_ERROR_MESSAGE
    assert "leak" not in str(exc_info.value)


async def test_owned_route_client_is_closed_after_success(monkeypatch: pytest.MonkeyPatch) -> None:
    constructed: list[_FakeCodexClient] = []

    def _owned_factory(_session: object) -> _FakeCodexClient:
        client = _FakeCodexClient(response=_sse_response([_completed_frame()]))
        constructed.append(client)
        return client

    monkeypatch.setattr(grok_module, "CodexClient", _owned_factory)
    monkeypatch.setattr(grok_module, "create_codex_session", lambda: object())

    events = await _collect(stream_grok_response(_payload(), access_token="tok", route=ROUTE))

    assert [event.event_type for event in events] == ["response.completed"]
    assert constructed[0].closed == 1


async def test_owned_route_client_is_closed_after_upstream_error(monkeypatch: pytest.MonkeyPatch) -> None:
    constructed: list[_FakeCodexClient] = []

    def _owned_factory(_session: object) -> _FakeCodexClient:
        client = _FakeCodexClient(response=_error_response(401, b'{"error":"invalid token"}'))
        constructed.append(client)
        return client

    monkeypatch.setattr(grok_module, "CodexClient", _owned_factory)
    monkeypatch.setattr(grok_module, "create_codex_session", lambda: object())

    generator = stream_grok_response(_payload(), access_token="tok", route=ROUTE)
    with pytest.raises(GrokUpstreamError) as exc_info:
        await _collect(generator)
    assert exc_info.value.code == "invalid_credentials"
    assert constructed[0].closed == 1


async def test_routed_response_released_on_early_break() -> None:
    frames = [_frame("response.created", {"type": "response.created"}), _completed_frame()]
    response = _sse_response(frames)
    client = _FakeCodexClient(response=response)

    generator = stream_grok_response(_payload(), access_token="tok", route=ROUTE, codex_client=cast(Any, client))
    async for _event in generator:
        break
    await generator.aclose()

    assert response.released == 1


async def test_routed_midstream_eof_raises_truncated() -> None:
    frames = [_frame("response.created", {"type": "response.created"})]
    response = _sse_response(frames)
    client = _FakeCodexClient(response=response)

    generator = stream_grok_response(_payload(), access_token="tok", route=ROUTE, codex_client=cast(Any, client))
    with pytest.raises(GrokStreamError) as exc_info:
        await _collect(generator)
    assert exc_info.value.code == "stream_truncated"
    assert response.released == 1


# -- terminal recognition (payload-only terminals, no reads past the terminal) --


async def test_payload_only_terminal_completes_without_truncation(monkeypatch: pytest.MonkeyPatch) -> None:
    """A terminal framed without an ``event:`` header is still a terminal, not a truncation."""

    payload_only = _frame(
        None,
        {
            "type": "response.completed",
            "response": {"id": "resp_grok_2", "usage": {"input_tokens": 1, "output_tokens": 1}},
        },
    )
    session = _FakeSession(response=_sse_response([payload_only]))
    _install_session(monkeypatch, session)

    events = await _collect(stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True))

    assert [event.payload.get("type") for event in events] == ["response.completed"]
    assert grok_usage_from_event(events[0].payload) == {"input_tokens": 1, "output_tokens": 1}


async def test_typeless_error_payload_is_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """A typeless ``{"error": {...}}`` record is the ``error`` terminal, like the wrapper reads it."""

    created = _frame("response.created", {"type": "response.created"})
    bare_error = _frame(None, {"error": {"message": "upstream boom"}})
    session = _FakeSession(response=_sse_response([created, bare_error]))
    _install_session(monkeypatch, session)

    events = await _collect(stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True))

    assert events[-1].payload == {"error": {"message": "upstream boom"}}


async def test_relay_stops_at_the_first_terminal_without_reading_further(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bytes after the first terminal are never read, so a trailing chunk error never surfaces."""

    trailing = _frame("response.output_text.delta", {"type": "response.output_text.delta", "delta": "after"})
    response = _FakeResponse(
        status=200,
        headers=SSE_HEADERS,
        chunks=[_completed_frame(), trailing],
        error_after=ValueError("read after the terminal"),
    )
    session = _FakeSession(response=response)
    _install_session(monkeypatch, session)

    events = await _collect(stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True))

    assert [event.payload.get("type") for event in events] == ["response.completed"]


async def test_payload_only_nonterminal_type_still_truncates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Control: a payload-only *non*-terminal type does not satisfy the terminal contract."""

    delta = _frame(None, {"type": "response.output_text.delta", "delta": "hi"})
    session = _FakeSession(response=_sse_response([delta]))
    _install_session(monkeypatch, session)

    with pytest.raises(GrokStreamError) as exc_info:
        await _collect(stream_grok_response(_payload(), access_token="tok", allow_direct_egress=True))
    assert exc_info.value.code == "stream_truncated"
