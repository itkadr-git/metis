"""Unit coverage for the Gemini Code Assist serving transport.

Focus: deterministic fake-transport behavior of the Code Assist client --
pinned endpoint/method URLs, route and direct-egress guards, buffered setup
and generateContent exchanges, typed envelope mappings, non-2xx
classification (401/403/429/quota/other), malformed response handling, SSE
framing (fragmentation, CRLF, multi-line data, comments, EOF flush,
truncation-free clean end), size/idle/total bounds, cancellation cleanup and
credential-safe transport errors on both egress paths. No production DB and
no real tokens: every fake carries marker strings that must never leak.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterable
from contextlib import AbstractAsyncContextManager, AbstractContextManager
from datetime import datetime, timezone
from typing import Any

import aiohttp
import anyio
import pytest

import app.core.clients.gemini_code_assist as gemini_module
from app.core.clients.codex import CodexClient, CodexTransportError
from app.core.clients.gemini_code_assist import (
    GEMINI_CODE_ASSIST_API_VERSION,
    GEMINI_CODE_ASSIST_ENDPOINT,
    GEMINI_DEADLINE_MESSAGE,
    GEMINI_ERROR_MESSAGES,
    GEMINI_GENERIC_ERROR_MESSAGE,
    GEMINI_OPERATION_FAILED_MESSAGE,
    GEMINI_OPERATION_TIMEOUT_MESSAGE,
    GEMINI_TRANSPORT_ERROR_MESSAGE,
    GeminiCodeAssistStreamError,
    GeminiCodeAssistUpstreamError,
    await_code_assist_operation,
    base_code_assist_url,
    build_code_assist_headers,
    code_assist_method_url,
    code_assist_operation_from_payload,
    code_assist_operation_url,
    code_assist_response_from_payload,
    code_assist_stream_event_from_payload,
    code_assist_stream_url,
    generate_content,
    get_code_assist_operation,
    load_code_assist,
    onboard_user,
    stream_generate_content,
    usage_metadata_from_response,
)
from app.core.clients.stream_errors import StreamEventTooLargeError, StreamIdleTimeoutError
from app.core.upstream_proxy import ResolvedProxyEndpoint, ResolvedUpstreamRoute

pytestmark = pytest.mark.unit

ROUTE = ResolvedUpstreamRoute(
    mode="account_bound",
    pool_id="pool_gemini",
    endpoint=ResolvedProxyEndpoint("ep_gemini", "socks5", "proxy.test", 1080),
)
BASE_URL = f"{GEMINI_CODE_ASSIST_ENDPOINT}/{GEMINI_CODE_ASSIST_API_VERSION}"
TEST_BASE_URL = "http://codeassist.test/v1internal"
TOKEN = "ya29.secret-token-marker"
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
    """Never delivers a chunk; proves the idle gap and deadline bounds fire."""

    def iter_chunked(self, _size: int) -> AsyncIterator[bytes]:
        return self._iter()

    async def _iter(self) -> AsyncIterator[bytes]:
        await asyncio.sleep(30)
        yield b""


class _FakeStreamResponse:
    def __init__(
        self,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
        chunks: list[bytes] | None = None,
        hanging: bool = False,
        error_after: BaseException | None = None,
    ) -> None:
        self.status = status
        self.status_code = status
        self.headers = SSE_HEADERS if headers is None else headers
        self.content: Any = _HangingContent() if hanging else _FakeContent(chunks or [], error_after=error_after)
        self.released = 0

    async def __aenter__(self) -> _FakeStreamResponse:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        del exc_type, exc, tb
        self.released += 1
        return False

    async def release(self) -> None:
        self.released += 1


class _FakeBufferedResponse:
    """Duck-typed buffered response for the routed CodexClient path."""

    def __init__(self, *, status: int = 200, data: Any = None, json_error: Exception | None = None) -> None:
        self.status = status
        self.status_code = status
        self._data = data
        self._json_error = json_error

    def json(self, **kwargs: Any) -> Any:
        del kwargs
        if self._json_error is not None:
            raise self._json_error
        return self._data

    async def read(self) -> bytes:
        return json.dumps(self._data).encode("utf-8") if self._data is not None else b""


class _FakeJsonContextResponse:
    """Duck-typed JSON response used by the direct (leased session) path."""

    def __init__(self, *, status: int, data: Any) -> None:
        self.status = status
        self._data = data
        self.exited = 0

    async def json(self, content_type: Any = None) -> Any:
        del content_type
        return self._data

    async def text(self) -> str:
        return json.dumps(self._data)

    async def __aenter__(self) -> _FakeJsonContextResponse:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        del exc_type, exc, tb
        self.exited += 1
        return False


class _FakeCodexClient(CodexClient):
    """Fake CodexClient returning one buffered or streaming response per call.

    Subclasses the real client (without its constructor: every used member is
    overridden) so ``codex_client=`` call sites satisfy the serving signatures
    under ``ty`` while keeping the recording behavior.
    """

    def __init__(self, responses: list[Any] | None = None, *, error: BaseException | None = None) -> None:
        self._responses = list(responses or [])
        self._error = error
        self.calls: list[dict[str, Any]] = []
        self.closed = 0

    async def request(self, method: str, url: str, *, route: Any = None, **kwargs: Any) -> Any:
        del route
        self.calls.append({"method": method, "url": url, **kwargs})
        if self._error is not None:
            raise self._error
        if self._responses:
            return self._responses.pop(0)
        raise AssertionError("fake codex client ran out of responses")

    async def close(self) -> None:
        self.closed += 1


class _FakeSession:
    """Fake aiohttp session for the direct (allow_direct_egress) path."""

    def __init__(self, *, response: Any = None, error: BaseException | None = None) -> None:
        self._response = response
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def _dispatch(self, method: str, url: str, **kwargs: Any) -> Any:
        self.calls.append({"method": method, "url": url, **kwargs})
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        return self._dispatch(method, url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> Any:
        return self._dispatch("POST", url, **kwargs)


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


class _FakeClock:
    """Deterministic monotonic reads; ``advance`` moves the tail value."""

    def __init__(self, values: list[float]) -> None:
        self._values = list(values)
        self._last = values[-1]

    def monotonic(self) -> float:
        if self._values:
            return self._values.pop(0)
        return self._last

    def time(self) -> float:
        return 1_700_000_000.0 + self.monotonic()

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.time(), tz=timezone.utc)

    def advance(self, delta: float) -> None:
        self._last += delta


class _VirtualScheduler:
    """Instant sleeps that advance the fake clock; real ``asyncio.wait_for``.

    The remaining ``Scheduler`` protocol members are honest pass-throughs: the
    Code Assist transport only exercises ``sleep`` and ``wait_for``, and the
    stubs keep the fake assignable to the protocol without pretending to own
    tasks it never spawned.
    """

    def __init__(self, clock: _FakeClock) -> None:
        self.clock = clock
        self.sleeps: list[float] = []

    @staticmethod
    def wait_for(fut: Any, timeout: float | None = None) -> Any:
        return asyncio.wait_for(fut, timeout)

    async def sleep(self, delay: float, result: Any = None) -> Any:
        self.sleeps.append(delay)
        self.clock.advance(delay)
        return result

    async def wait(
        self,
        fs: Iterable[asyncio.Future[Any]],
        *,
        timeout: float | None = None,
        return_when: str = asyncio.ALL_COMPLETED,
    ) -> tuple[set[asyncio.Future[Any]], set[asyncio.Future[Any]]]:
        futures = set(fs)
        return await asyncio.wait(futures, timeout=timeout, return_when=return_when)

    def create_task(self, coroutine: Any, *, name: str | None = None) -> asyncio.Task[Any]:
        return asyncio.create_task(coroutine, name=name)

    def fail_after(self, delay: float) -> AbstractContextManager[Any]:
        return anyio.fail_after(delay)

    def timeout(self, delay: float) -> AbstractAsyncContextManager[Any]:
        return asyncio.timeout(delay)

    async def drain(self) -> None:
        await asyncio.sleep(0)

    async def cancel_owned_tasks(self) -> None:
        return None


def _install_session(monkeypatch: pytest.MonkeyPatch, session: _FakeSession) -> _SessionLease:
    lease = _SessionLease(session)
    monkeypatch.setattr(gemini_module, "lease_http_session", lease)
    return lease


def _install_owned_client(
    monkeypatch: pytest.MonkeyPatch, responses: list[Any], *, error: BaseException | None = None
) -> list[_FakeCodexClient]:
    """Replace the module's CodexClient factory with a recording stub."""
    created: list[_FakeCodexClient] = []

    class _OwnedClient(_FakeCodexClient):
        def __init__(self, _session: Any = None) -> None:
            super().__init__(responses, error=error)
            created.append(self)

    monkeypatch.setattr(gemini_module, "CodexClient", _OwnedClient)
    monkeypatch.setattr(gemini_module, "create_codex_session", lambda **_kwargs: object())
    return created


# -- helpers -------------------------------------------------------------------


async def _events(
    client: Any = None,
    *,
    payload: Any = None,
    route: ResolvedUpstreamRoute | None = ROUTE,
    **kwargs: Any,
) -> list[Any]:
    """Relay one fake Code Assist stream; keyword passthrough keeps call sites short."""
    body = payload if payload is not None else _envelope()
    if client is not None:
        kwargs["codex_client"] = client
    return [event async for event in stream_generate_content(body, access_token=TOKEN, route=route, **kwargs)]


def _envelope(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": "gemini-2.5-flash",
        "project": "proj-123",
        "user_prompt_id": "prompt-1",
        "request": {
            "contents": [{"role": "user", "parts": [{"text": "Reply exactly: OK"}]}],
        },
    }
    payload.update(overrides)
    return payload


def _sse_frame(payload: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload, separators=(',', ':'))}\n\n".encode("utf-8")


def _stream_envelope(total_tokens: int = 5) -> dict[str, Any]:
    return {
        "response": {
            "candidates": [{"content": {"parts": [{"text": "OK"}], "role": "model"}}],
            "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 2, "totalTokenCount": total_tokens},
            "modelVersion": "gemini-2.5-flash",
        },
        "traceId": "trace-1",
    }


def _load_response() -> dict[str, Any]:
    return {
        "currentTier": {"id": "free-tier", "name": "Free"},
        "allowedTiers": [{"id": "free-tier", "isDefault": True}],
        "cloudaicompanionProject": "proj-123",
    }


def _error_body(status: str, message: str) -> dict[str, Any]:
    return {"error": {"code": 16, "status": status, "message": message}}


# -- URL and header facts -------------------------------------------------------


def test_pinned_url_facts() -> None:
    assert base_code_assist_url() == BASE_URL
    assert base_code_assist_url(TEST_BASE_URL + "/") == TEST_BASE_URL
    assert code_assist_method_url("loadCodeAssist") == f"{BASE_URL}:loadCodeAssist"
    assert code_assist_method_url("onboardUser", TEST_BASE_URL) == f"{TEST_BASE_URL}:onboardUser"
    assert code_assist_method_url("generateContent") == f"{BASE_URL}:generateContent"
    assert code_assist_stream_url() == f"{BASE_URL}:streamGenerateContent?alt=sse"
    assert code_assist_stream_url(TEST_BASE_URL) == f"{TEST_BASE_URL}:streamGenerateContent?alt=sse"
    assert code_assist_operation_url("operations/abc_123") == f"{BASE_URL}/operations/abc_123"
    assert code_assist_operation_url("/operations/x", TEST_BASE_URL) == f"{TEST_BASE_URL}/operations/x"


def test_build_headers_bearer_and_request_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gemini_module, "get_request_id", lambda: "req-42")
    headers = build_code_assist_headers(TOKEN, accept_sse=True)
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert headers["Content-Type"] == "application/json"
    assert headers["Accept"] == "text/event-stream"
    assert headers["x-request-id"] == "req-42"
    plain = build_code_assist_headers(TOKEN)
    assert "Accept" not in plain


def test_build_headers_without_request_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gemini_module, "get_request_id", lambda: None)
    assert "x-request-id" not in build_code_assist_headers(TOKEN)


# -- input validation -----------------------------------------------------------


async def test_payload_must_be_mapping() -> None:
    with pytest.raises(ValueError, match="JSON object"):
        await load_code_assist(["not", "a", "mapping"], access_token=TOKEN, allow_direct_egress=True)  # ty: ignore[invalid-argument-type]


async def test_payload_must_be_json_serializable() -> None:
    with pytest.raises(ValueError, match="valid JSON"):
        await generate_content(
            {"model": "m", "request": {"bad": object()}},  # ty: ignore[invalid-argument-type]
            access_token=TOKEN,
            allow_direct_egress=True,
        )


async def test_payload_is_not_mutated() -> None:
    payload = _envelope()
    client = _FakeCodexClient([_FakeBufferedResponse(data=_stream_envelope())])
    await generate_content(payload, access_token=TOKEN, route=ROUTE, codex_client=client)
    assert payload == _envelope()


async def test_missing_token_is_invalid_request_on_every_op() -> None:
    for operation in (
        lambda: load_code_assist(_envelope(), access_token="   ", route=ROUTE),
        lambda: onboard_user(_envelope(), access_token="", route=ROUTE),
        lambda: get_code_assist_operation("operations/x", access_token="", route=ROUTE),
        lambda: generate_content(_envelope(), access_token="", route=ROUTE),
    ):
        with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
            await operation()
        error = exc_info.value
        assert error.code == "invalid_request"
        assert error.message == "Gemini Code Assist serving requires an access token"


async def test_stream_requires_token_before_dispatch() -> None:
    generator = stream_generate_content(_envelope(), access_token=" ", route=ROUTE)
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        async for _ in generator:
            pass
    assert exc_info.value.code == "invalid_request"


# -- egress guards --------------------------------------------------------------


async def test_every_op_requires_route_or_direct_opt_in() -> None:
    operations = (
        lambda: load_code_assist(_envelope(), access_token=TOKEN),
        lambda: onboard_user(_envelope(), access_token=TOKEN),
        lambda: get_code_assist_operation("operations/x", access_token=TOKEN),
        lambda: await_code_assist_operation("operations/x", access_token=TOKEN),
        lambda: generate_content(_envelope(), access_token=TOKEN),
    )
    for operation in operations:
        with pytest.raises(ValueError, match="allow_direct_egress=True"):
            await operation()

    async def _drain_stream() -> None:
        async for _ in stream_generate_content(_envelope(), access_token=TOKEN):
            pass

    with pytest.raises(ValueError, match="allow_direct_egress=True"):
        await _drain_stream()


# -- buffered exchanges: routed and direct --------------------------------------


async def test_load_route_returns_object_and_closes_owned_client(monkeypatch: pytest.MonkeyPatch) -> None:
    created = _install_owned_client(monkeypatch, [_FakeBufferedResponse(data=_load_response())])
    result = await load_code_assist(_envelope(), access_token=TOKEN, route=ROUTE)
    assert result == _load_response()
    assert created[0].closed == 1
    call = created[0].calls[0]
    assert call["method"] == "POST"
    assert call["url"] == f"{BASE_URL}:loadCodeAssist"
    assert call["json"]["model"] == "gemini-2.5-flash"
    assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"


async def test_provided_codex_client_is_not_closed() -> None:
    client = _FakeCodexClient([_FakeBufferedResponse(data=_load_response())])
    await load_code_assist(_envelope(), access_token=TOKEN, route=ROUTE, codex_client=client)
    assert client.closed == 0


async def test_onboard_user_maps_operation_envelope(monkeypatch: pytest.MonkeyPatch) -> None:
    created = _install_owned_client(
        monkeypatch,
        [_FakeBufferedResponse(data={"name": "operations/onb", "done": False, "response": None})],
    )
    operation = await onboard_user(
        {"tierId": "free-tier", "metadata": {"ideType": "IDE_UNSPECIFIED", "pluginType": "GEMINI"}},
        access_token=TOKEN,
        route=ROUTE,
    )
    assert operation.name == "operations/onb"
    assert operation.done is False
    assert operation.response is None
    assert created[0].calls[0]["url"] == f"{BASE_URL}:onboardUser"


async def test_generate_content_via_direct_egress(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeJsonContextResponse(status=200, data=_stream_envelope(total_tokens=9)))
    lease = _install_session(monkeypatch, session)
    result = await generate_content(_envelope(), access_token=TOKEN, allow_direct_egress=True, base_url=TEST_BASE_URL)
    assert result.response == _stream_envelope(total_tokens=9)["response"]
    assert result.usage is not None
    assert result.usage.total_token_count == 9
    assert result.model_version == "gemini-2.5-flash"
    assert result.trace_id == "trace-1"
    assert lease.released == 1
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == f"{TEST_BASE_URL}:generateContent"


async def test_get_operation_via_route(monkeypatch: pytest.MonkeyPatch) -> None:
    created = _install_owned_client(
        monkeypatch,
        [
            _FakeBufferedResponse(
                data={"name": "operations/onb", "done": True, "response": {"cloudaicompanionProject": {"id": "p1"}}}
            )
        ],  # noqa: E501
    )
    operation = await get_code_assist_operation("operations/onb", access_token=TOKEN, route=ROUTE)
    assert operation.done is True
    assert operation.response == {"cloudaicompanionProject": {"id": "p1"}}
    assert created[0].calls[0]["method"] == "GET"
    assert created[0].calls[0]["url"] == f"{BASE_URL}/operations/onb"


async def test_empty_operation_name_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    created = _install_owned_client(monkeypatch, [])
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        await get_code_assist_operation("   ", access_token=TOKEN, route=ROUTE)
    assert exc_info.value.code == "invalid_request"
    with pytest.raises(GeminiCodeAssistUpstreamError):
        await await_code_assist_operation("", access_token=TOKEN, route=ROUTE)
    assert created == []  # rejected before any transport is built


# -- LRO polling ----------------------------------------------------------------


async def test_await_operation_polls_until_done() -> None:
    clock = _FakeClock([0.0])
    scheduler = _VirtualScheduler(clock)
    client = _FakeCodexClient(
        [
            _FakeBufferedResponse(data={"name": "operations/onb", "done": False}),
            _FakeBufferedResponse(
                data={"name": "operations/onb", "done": True, "response": {"cloudaicompanionProject": {"id": "p9"}}}
            ),
        ]
    )
    operation = await await_code_assist_operation(
        "operations/onb", access_token=TOKEN, route=ROUTE, codex_client=client, scheduler=scheduler, clock=clock
    )
    assert operation.done is True
    assert operation.response == {"cloudaicompanionProject": {"id": "p9"}}
    assert scheduler.sleeps == [5.0]
    assert len(client.calls) == 2


async def test_await_operation_fails_on_terminal_error() -> None:
    client = _FakeCodexClient(
        [_FakeBufferedResponse(data={"name": "operations/onb", "done": True, "error": {"code": 7}})]
    )
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        await await_code_assist_operation("operations/onb", access_token=TOKEN, route=ROUTE, codex_client=client)
    assert exc_info.value.code == "operation_failed"
    assert exc_info.value.message == GEMINI_OPERATION_FAILED_MESSAGE


async def test_await_operation_poll_deadline_exceeded() -> None:
    clock = _FakeClock([0.0])
    scheduler = _VirtualScheduler(clock)
    client = _FakeCodexClient(
        [
            _FakeBufferedResponse(data={"name": "operations/onb", "done": False}),
            _FakeBufferedResponse(data={"name": "operations/onb", "done": False}),
        ]
    )
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        await await_code_assist_operation(
            "operations/onb",
            access_token=TOKEN,
            route=ROUTE,
            codex_client=client,
            timeout_seconds=2.0,
            scheduler=scheduler,
            clock=clock,
        )
    assert exc_info.value.code == "operation_timeout"
    assert exc_info.value.message == GEMINI_OPERATION_TIMEOUT_MESSAGE
    # The last sleep is clamped to the remaining budget: exactly one sleep, up to the deadline.
    assert scheduler.sleeps == [2.0]
    assert len(client.calls) == 1
    assert client.calls[0]["timeout"].total == 2.0


async def test_await_operation_transport_failure_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    created = _install_owned_client(monkeypatch, [], error=CodexTransportError("boom"))
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        await await_code_assist_operation("operations/onb", access_token=TOKEN, route=ROUTE)
    assert exc_info.value.code == "transport_error"
    assert created[0].closed == 1


# -- non-2xx classification -----------------------------------------------------


async def test_non_2xx_classification_route_path(monkeypatch: pytest.MonkeyPatch) -> None:
    cases: list[tuple[int, Any, str, str, int | None]] = [
        (401, {}, "invalid_credentials", GEMINI_ERROR_MESSAGES["invalid_credentials"], 401),
        (403, {}, "credential_forbidden", GEMINI_ERROR_MESSAGES["credential_forbidden"], 403),
        (429, {}, "rate_limited", GEMINI_ERROR_MESSAGES["rate_limited"], 429),
        (
            429,
            _error_body("RESOURCE_EXHAUSTED", "leaked-secret-marker"),
            "quota_exhausted",
            GEMINI_ERROR_MESSAGES["quota_exhausted"],
            429,
        ),
        (500, {}, "http_500", GEMINI_GENERIC_ERROR_MESSAGE, 500),
    ]
    for status, data, code, message, expected_status in cases:
        client = _FakeCodexClient([_FakeBufferedResponse(status=status, data=data)])
        with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
            await generate_content(_envelope(), access_token=TOKEN, route=ROUTE, codex_client=client)
        error = exc_info.value
        assert error.code == code, f"status {status}"
        assert error.message == message, f"status {status}"
        assert error.status_code == expected_status, f"status {status}"
        assert "leaked-secret-marker" not in str(error)


async def test_non_2xx_direct_path_quota_refinement(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeJsonContextResponse(status=429, data=_error_body("RESOURCE_EXHAUSTED", "leaked-secret-marker"))
    )
    _install_session(monkeypatch, session)
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        await load_code_assist(_envelope(), access_token=TOKEN, allow_direct_egress=True)
    assert exc_info.value.code == "quota_exhausted"
    assert exc_info.value.status_code == 429
    assert "leaked-secret-marker" not in str(exc_info.value)


async def test_invalid_json_error_body_maps_to_generic() -> None:
    client = _FakeCodexClient(
        [_FakeBufferedResponse(status=502, data=None, json_error=ValueError("<html>bad gateway"))]
    )
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        await generate_content(_envelope(), access_token=TOKEN, route=ROUTE, codex_client=client)
    assert exc_info.value.code == "http_502"
    assert exc_info.value.message == GEMINI_GENERIC_ERROR_MESSAGE


async def test_non_mapping_success_body_is_invalid_response(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeCodexClient([_FakeBufferedResponse(data=["not", "an", "object"])])
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        await load_code_assist(_envelope(), access_token=TOKEN, route=ROUTE, codex_client=client)
    assert exc_info.value.code == "invalid_response"
    client = _FakeCodexClient([_FakeBufferedResponse(data={"traceId": "t"})])
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        await generate_content(_envelope(), access_token=TOKEN, route=ROUTE, codex_client=client)
    assert exc_info.value.code == "invalid_response"


async def test_non_mapping_operation_body_is_invalid_response(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeCodexClient([_FakeBufferedResponse(data="not an object")])
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        await get_code_assist_operation("operations/x", access_token=TOKEN, route=ROUTE, codex_client=client)
    assert exc_info.value.code == "invalid_response"


# -- typed envelope mappings ----------------------------------------------------


def test_response_envelope_mapping() -> None:
    payload = _stream_envelope()
    mapped = code_assist_response_from_payload(payload)
    assert mapped.response is payload["response"]
    assert mapped.model_version == "gemini-2.5-flash"
    assert mapped.trace_id == "trace-1"
    assert mapped.usage is not None
    assert mapped.usage.prompt_token_count == 3
    assert mapped.usage.candidates_token_count == 2
    assert mapped.usage.total_token_count == 5


def test_stream_event_allows_absent_response_object() -> None:
    event = code_assist_stream_event_from_payload({"traceId": "t1"})
    assert event.response is None
    assert event.usage is None
    assert event.trace_id == "t1"


def test_operation_mapping_strict_fields() -> None:
    operation = code_assist_operation_from_payload({"name": "operations/onb", "done": True})
    assert operation.name == "operations/onb"
    assert operation.done is True
    assert operation.response is None
    assert operation.error is None
    pending = code_assist_operation_from_payload({"name": 42, "done": "yes", "response": [], "error": "boom"})
    assert pending.name is None
    assert pending.done is False
    assert pending.response is None
    assert pending.error is None


def test_usage_metadata_extraction_is_strict() -> None:
    usage = usage_metadata_from_response(
        {
            "usageMetadata": {
                "promptTokenCount": 11,
                "candidatesTokenCount": True,
                "totalTokenCount": "12",
                "thoughtsTokenCount": 13.5,
                "cachedContentTokenCount": 14,
                "toolUsePromptTokenCount": None,
                "futureField": 15,
            }
        }
    )
    assert usage == gemini_module.GeminiUsageMetadata(
        prompt_token_count=11,
        candidates_token_count=None,
        total_token_count=None,
        thoughts_token_count=None,
        cached_content_token_count=14,
        tool_use_prompt_token_count=None,
    )
    assert usage_metadata_from_response({"candidates": []}) is None
    assert usage_metadata_from_response(None) is None


# -- credential-safe transport failures -----------------------------------------


async def test_route_transport_error_is_fixed_and_unchained(monkeypatch: pytest.MonkeyPatch) -> None:
    hostile = CodexTransportError("Bearer ya29.secret-token-marker failed via socks://user:pass@proxy.test:1080")
    client = _FakeCodexClient([], error=hostile)
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        await load_code_assist(_envelope(), access_token=TOKEN, route=ROUTE, codex_client=client)
    error = exc_info.value
    assert error.code == "transport_error"
    assert error.message == GEMINI_TRANSPORT_ERROR_MESSAGE
    assert error.status_code is None
    assert "secret-token-marker" not in str(error)
    assert "proxy.test" not in str(error)
    assert error.__cause__ is None
    assert error.__suppress_context__ is True


async def test_direct_transport_error_is_fixed(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(error=aiohttp.ClientError("proxy credentials leaked user:pass@prx"))
    _install_session(monkeypatch, session)
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        await generate_content(_envelope(), access_token=TOKEN, allow_direct_egress=True)
    assert exc_info.value.message == GEMINI_TRANSPORT_ERROR_MESSAGE
    assert "user:pass" not in str(exc_info.value)


async def test_stream_route_transport_failure_logs_type_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    client = _FakeCodexClient([], error=CodexTransportError("Bearer ya29.secret-token-marker leaked"))
    with caplog.at_level(logging.WARNING, logger="app.core.clients.gemini_code_assist"):
        generator = stream_generate_content(_envelope(), access_token=TOKEN, route=ROUTE, codex_client=client)
        with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
            async for _ in generator:
                pass
    assert exc_info.value.message == GEMINI_TRANSPORT_ERROR_MESSAGE
    assert client.closed == 0  # provided clients stay owned by the caller
    assert "secret-token-marker" not in caplog.text
    assert "CodexTransportError" in caplog.text


async def test_stream_direct_mid_read_transport_loss_is_translated(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeStreamResponse(
            chunks=[_sse_frame(_stream_envelope())],
            error_after=aiohttp.ClientError("dropped user:pass@prx"),
        )
    )
    _install_session(monkeypatch, session)
    consumed = 0
    with pytest.raises(GeminiCodeAssistStreamError) as exc_info:
        async for _event in stream_generate_content(_envelope(), access_token=TOKEN, allow_direct_egress=True):
            consumed += 1
    assert consumed == 1
    assert exc_info.value.code == "transport_error"
    assert exc_info.value.message == GEMINI_TRANSPORT_ERROR_MESSAGE
    assert "user:pass" not in str(exc_info.value)
    assert session.calls[0]["url"].endswith(":streamGenerateContent?alt=sse")


# -- streaming: success and SSE framing -----------------------------------------


async def test_stream_success_via_route_relays_envelopes() -> None:
    frames = [_stream_envelope(total_tokens=5), _stream_envelope(total_tokens=8)]
    client = _FakeCodexClient([_FakeStreamResponse(chunks=[_sse_frame(frame) for frame in frames])])
    events = await _events(client)
    assert len(events) == 2
    assert events[0].usage is not None and events[0].usage.total_token_count == 5
    assert events[1].usage is not None and events[1].usage.total_token_count == 8
    assert all(event.trace_id == "trace-1" for event in events)
    call = client.calls[0]
    assert call["buffer_response"] is False
    assert call["headers"]["Accept"] == "text/event-stream"
    assert call["json"] == _envelope()


async def test_stream_route_releases_response_and_keeps_provided_client_open() -> None:
    response = _FakeStreamResponse(chunks=[_sse_frame(_stream_envelope())])
    client = _FakeCodexClient([response])
    generator = stream_generate_content(_envelope(), access_token=TOKEN, route=ROUTE, codex_client=client)
    async for _ in generator:
        break
    assert response.released == 0  # a suspended relay still holds the upstream response
    await generator.aclose()
    assert response.released == 1
    assert client.closed == 0  # provided clients stay owned by the caller


async def test_stream_owned_client_closed_after_clean_end(monkeypatch: pytest.MonkeyPatch) -> None:
    created = _install_owned_client(monkeypatch, [_FakeStreamResponse(chunks=[_sse_frame(_stream_envelope())])])
    events = [event async for event in stream_generate_content(_envelope(), access_token=TOKEN, route=ROUTE)]
    assert len(events) == 1
    assert created[0].closed == 1


async def test_stream_success_via_direct_egress(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeStreamResponse(chunks=[_sse_frame(_stream_envelope())]))
    lease = _install_session(monkeypatch, session)
    events = await _events(route=None, allow_direct_egress=True)
    assert len(events) == 1
    assert lease.released == 1


def _fragment(*parts: bytes, sizes: tuple[int, ...] | None = None) -> list[bytes]:
    """Split the concatenated bytes into chunks of ``sizes`` (default: 7 bytes)."""
    data = b"".join(parts)
    if sizes is None:
        sizes = tuple([7] * (len(data) // 7 + 1))
    chunks: list[bytes] = []
    position = 0
    for size in sizes:
        chunks.append(data[position : position + size])
        position += size
    if position < len(data):
        chunks.append(data[position:])
    return [chunk for chunk in chunks if chunk]


async def test_stream_frames_fragmented_across_chunks() -> None:
    frame = _sse_frame(_stream_envelope())
    response = _FakeStreamResponse(chunks=_fragment(frame, sizes=(5, 11, 3, 40)))
    client = _FakeCodexClient([response])
    events = await _events(client)
    assert len(events) == 1
    assert events[0].usage is not None and events[0].usage.total_token_count == 5


async def test_stream_crlf_framing() -> None:
    frame = _sse_frame(_stream_envelope()).replace(b"\n\n", b"\r\n\r\n")
    assert frame.endswith(b"\r\n\r\n")
    client = _FakeCodexClient([_FakeStreamResponse(chunks=[frame])])
    events = await _events(client)
    assert len(events) == 1


async def test_stream_multiline_data_is_joined() -> None:
    block = b'data: {"response":\ndata: {"candidates": []}}\n\n'
    client = _FakeCodexClient([_FakeStreamResponse(chunks=[block])])
    events = await _events(client)
    assert len(events) == 1
    assert events[0].payload == {"response": {"candidates": []}}
    assert events[0].response == {"candidates": []}


async def test_stream_skips_comments_and_non_data_blocks() -> None:
    frames = b": keepalive\n\n" + b"id: 42\n\n" + _sse_frame(_stream_envelope()) + b": trailing comment\n\n"
    client = _FakeCodexClient([_FakeStreamResponse(chunks=[frames])])
    events = await _events(client)
    assert len(events) == 1


async def test_stream_skips_malformed_and_non_object_data() -> None:
    blocks = (
        b"data: {broken json\n\n"
        + b"data: [1, 2, 3]\n\n"
        + b'data: "just a string"\n\n'
        + b"data: [DONE]\n\n"
        + _sse_frame(_stream_envelope())
    )
    client = _FakeCodexClient([_FakeStreamResponse(chunks=[blocks])])
    events = await _events(client)
    assert len(events) == 1


async def test_stream_flushes_final_frame_without_trailing_blank_line() -> None:
    raw = _sse_frame(_stream_envelope())
    truncated = raw[:-2]  # strip the terminating blank line
    client = _FakeCodexClient([_FakeStreamResponse(chunks=[truncated])])
    events = await _events(client)
    assert len(events) == 1
    assert events[0].usage is not None


async def test_stream_clean_eof_without_frames_is_not_truncation() -> None:
    client = _FakeCodexClient([_FakeStreamResponse(chunks=[])])
    events = await _events(client)
    assert events == []
    assert client.closed == 0  # provided clients stay owned by the caller


async def test_stream_response_absent_in_frame_is_allowed() -> None:
    client = _FakeCodexClient(
        [_FakeStreamResponse(chunks=[_sse_frame({"traceId": "t"}), _sse_frame(_stream_envelope())])]
    )
    events = await _events(client)
    assert len(events) == 2
    assert events[0].response is None
    assert events[1].response is not None


# -- streaming: eager head classification ---------------------------------------


async def test_stream_non_2xx_fails_before_any_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    response = _FakeStreamResponse(
        status=403,
        headers={"Content-Type": "text/event-stream"},
        chunks=[_sse_frame(_stream_envelope())],
    )
    client = _FakeCodexClient([response])
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        async for _ in stream_generate_content(_envelope(), access_token=TOKEN, route=ROUTE, codex_client=client):
            pass
    assert exc_info.value.code == "credential_forbidden"
    assert exc_info.value.status_code == 403
    assert response.released == 1


async def test_stream_non_2xx_body_refines_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    response = _FakeStreamResponse(
        status=429,
        headers={"Content-Type": "application/json"},
        chunks=[json.dumps(_error_body("RESOURCE_EXHAUSTED", "leaked-secret-marker")).encode("utf-8")],
    )
    client = _FakeCodexClient([response])
    with pytest.raises(GeminiCodeAssistUpstreamError) as exc_info:
        async for _ in stream_generate_content(_envelope(), access_token=TOKEN, route=ROUTE, codex_client=client):
            pass
    assert exc_info.value.code == "quota_exhausted"
    assert "leaked-secret-marker" not in str(exc_info.value)


async def test_stream_non_sse_success_head_is_invalid_response() -> None:
    response = _FakeStreamResponse(headers={"Content-Type": "application/json"}, chunks=[b"{}"])
    client = _FakeCodexClient([response])
    with pytest.raises(GeminiCodeAssistStreamError) as exc_info:
        async for _ in stream_generate_content(_envelope(), access_token=TOKEN, route=ROUTE, codex_client=client):
            pass
    error = exc_info.value
    assert error.code == "invalid_response"
    assert error.status_code == 200
    assert response.released == 1


async def test_stream_non_sse_direct_path(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeStreamResponse(headers={"Content-Type": "text/plain"}, chunks=[b"nope"]))
    _install_session(monkeypatch, session)
    with pytest.raises(GeminiCodeAssistStreamError) as exc_info:
        async for _ in stream_generate_content(_envelope(), access_token=TOKEN, allow_direct_egress=True):
            pass
    assert exc_info.value.code == "invalid_response"


# -- streaming bounds -----------------------------------------------------------


async def test_stream_frame_size_bound() -> None:
    big_frame = b"data: " + json.dumps(_stream_envelope(total_tokens=1)).encode("utf-8") + b"\n\n"
    client = _FakeCodexClient([_FakeStreamResponse(chunks=[big_frame])])
    with pytest.raises(StreamEventTooLargeError) as exc_info:
        async for _ in stream_generate_content(
            _envelope(), access_token=TOKEN, route=ROUTE, codex_client=client, max_frame_bytes=64
        ):
            pass
    assert exc_info.value.limit_bytes == 64


async def test_stream_partial_block_size_bound() -> None:
    # A block without a blank line grows past the cap while buffered.
    oversized = b"data: " + b"x" * 200
    client = _FakeCodexClient([_FakeStreamResponse(chunks=[oversized])])
    with pytest.raises(StreamEventTooLargeError):
        async for _ in stream_generate_content(
            _envelope(), access_token=TOKEN, route=ROUTE, codex_client=client, max_frame_bytes=64
        ):
            pass


async def test_stream_total_size_bound() -> None:
    frames = _sse_frame(_stream_envelope()) * 4
    client = _FakeCodexClient([_FakeStreamResponse(chunks=[frames])])
    with pytest.raises(StreamEventTooLargeError):
        async for _ in stream_generate_content(
            _envelope(), access_token=TOKEN, route=ROUTE, codex_client=client, max_stream_bytes=len(frames) // 2
        ):
            pass


async def test_stream_idle_timeout() -> None:
    client = _FakeCodexClient([_FakeStreamResponse(hanging=True)])
    with pytest.raises(StreamIdleTimeoutError):
        async for _ in stream_generate_content(
            _envelope(), access_token=TOKEN, route=ROUTE, codex_client=client, idle_timeout_seconds=0.05
        ):
            pass


async def test_stream_idle_timeout_via_direct_path(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeStreamResponse(hanging=True))
    _install_session(monkeypatch, session)
    with pytest.raises(StreamIdleTimeoutError):
        async for _ in stream_generate_content(
            _envelope(), access_token=TOKEN, allow_direct_egress=True, idle_timeout_seconds=0.05
        ):
            pass


async def test_stream_total_deadline_bound() -> None:
    clock = _FakeClock([0.0, 10.0, 10.0])
    scheduler = _VirtualScheduler(clock)
    client = _FakeCodexClient([_FakeStreamResponse(hanging=True)])
    with pytest.raises(GeminiCodeAssistStreamError) as exc_info:
        async for _ in stream_generate_content(
            _envelope(),
            access_token=TOKEN,
            route=ROUTE,
            codex_client=client,
            idle_timeout_seconds=0.05,
            total_timeout_seconds=0.05,
            scheduler=scheduler,
            clock=clock,
        ):
            pass
    assert exc_info.value.code == "deadline_exceeded"
    assert exc_info.value.message == GEMINI_DEADLINE_MESSAGE


async def test_stream_deadline_not_confused_with_idle_when_time_advances() -> None:
    # Chunks keep arriving past the deadline: the next wait trips the total
    # deadline rather than the idle bound.
    frames = _sse_frame(_stream_envelope()) * 3
    clock = _FakeClock([0.0, 0.0, 100.0, 100.0])
    scheduler = _VirtualScheduler(clock)
    client = _FakeCodexClient([_FakeStreamResponse(chunks=[frames])])
    with pytest.raises(GeminiCodeAssistStreamError) as exc_info:
        async for _ in stream_generate_content(
            _envelope(),
            access_token=TOKEN,
            route=ROUTE,
            codex_client=client,
            total_timeout_seconds=50.0,
            scheduler=scheduler,
            clock=clock,
        ):
            pass
    assert exc_info.value.code == "deadline_exceeded"


# -- cancellation and cleanup ---------------------------------------------------


async def test_stream_consumer_cancellation_releases_everything() -> None:
    response = _FakeStreamResponse(chunks=[_sse_frame(_stream_envelope()), _sse_frame(_stream_envelope())])
    client = _FakeCodexClient([response])

    async def _consume() -> None:
        generator = stream_generate_content(_envelope(), access_token=TOKEN, route=ROUTE, codex_client=client)
        try:
            async for _ in generator:
                await asyncio.sleep(30)  # parked mid-consumption when cancelled
        finally:
            await generator.aclose()

    task = asyncio.ensure_future(_consume())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert response.released == 1
    assert client.closed == 0  # provided clients stay owned by the caller


async def test_stream_early_close_releases_response() -> None:
    response = _FakeStreamResponse(chunks=[_sse_frame(_stream_envelope()), _sse_frame(_stream_envelope())])
    client = _FakeCodexClient([response])
    generator = stream_generate_content(_envelope(), access_token=TOKEN, route=ROUTE, codex_client=client)
    async for _ in generator:
        break
    await generator.aclose()
    assert response.released == 1
    assert client.closed == 0  # provided clients stay owned by the caller


async def test_stream_cancellation_on_direct_path(monkeypatch: pytest.MonkeyPatch) -> None:
    response = _FakeStreamResponse(chunks=[_sse_frame(_stream_envelope()), _sse_frame(_stream_envelope())])
    session = _FakeSession(response=response)

    async def _consume() -> None:
        generator = stream_generate_content(_envelope(), access_token=TOKEN, allow_direct_egress=True)
        try:
            async for _ in generator:
                await asyncio.sleep(30)
        finally:
            await generator.aclose()

    _install_session(monkeypatch, session)
    task = asyncio.ensure_future(_consume())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert response.released == 1


# -- no unwelcome surfaces ------------------------------------------------------


async def test_client_never_touches_responses_translation() -> None:
    # The transport relays the upstream envelope verbatim: no Responses-API
    # fields are invented, and unknown envelope fields survive untouched.
    payload = _stream_envelope()
    payload["response"]["unknownFutureField"] = {"x": 1}
    client = _FakeCodexClient([_FakeStreamResponse(chunks=[_sse_frame(payload)])])
    events = await _events(client)
    assert len(events) == 1
    assert events[0].payload["response"]["unknownFutureField"] == {"x": 1}
    assert "choices" not in events[0].payload["response"]
    assert "object" not in events[0].payload["response"]


async def test_stream_idle_bound_uses_scheduler_wait_for(monkeypatch: pytest.MonkeyPatch) -> None:
    # The idle wait must go through the injected scheduler seam.
    clock = _FakeClock([0.0])
    scheduler = _VirtualScheduler(clock)
    observed: list[Any] = []
    original_wait_for = _VirtualScheduler.wait_for

    def _spy_wait_for(fut: Any, timeout: float | None = None) -> Any:
        observed.append(timeout)
        return original_wait_for(fut, timeout)

    scheduler.wait_for = _spy_wait_for  # type: ignore[method-assign]
    client = _FakeCodexClient([_FakeStreamResponse(chunks=[_sse_frame(_stream_envelope())])])
    events = [
        event
        async for event in stream_generate_content(
            _envelope(),
            access_token=TOKEN,
            route=ROUTE,
            codex_client=client,
            idle_timeout_seconds=7.5,
            scheduler=scheduler,
            clock=clock,
        )
    ]
    assert len(events) == 1
    assert observed and all(timeout == 7.5 for timeout in observed)
