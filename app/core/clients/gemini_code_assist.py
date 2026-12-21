"""Isolated Gemini Code Assist serving transport (Google subscription tier).

Serving-side counterpart of :mod:`app.core.clients.google_oauth`: that client
obtains the Google OAuth tokens, this module spends them against the Gemini
Code Assist API used by ``google-gemini/gemini-cli``. It carries already built
Code Assist request envelopes -- no OpenAI/Responses translation, no account
selection, no persistence, no dashboard surface. Every wire fact below is
pinned to the vendored reference (``refs/gemini-cli``,
``packages/core/src/code_assist/{server,converter,setup}.ts``):

- Endpoint ``https://cloudcode-pa.googleapis.com``, API ``v1internal``; the
  method URLs are ``{base}:loadCodeAssist``, ``{base}:onboardUser``,
  ``{base}:generateContent`` and ``{base}:streamGenerateContent?alt=sse``;
  LRO operations are fetched with ``GET {base}/{operation_name}``.
- Request envelope (converter.ts ``CAGenerateContentRequest``):
  ``{model, project, user_prompt_id, request:{contents, systemInstruction?,
  tools?, toolConfig?, generationConfig?, session_id?}}``. This module never
  builds that envelope; callers pass it ready-made and it is sent verbatim.
- Response envelope (converter.ts ``CaGenerateContentResponse``):
  ``{response:{candidates, usageMetadata, modelVersion}, traceId,
  consumedCredits?, remainingCredits?}``; SSE ``data:`` frames carry the same
  envelope, one ``GenerateContentResponse`` per frame. The SSE stream has no
  terminal event: a clean EOF is a complete stream (server.ts flushes the
  last buffered frame at EOF), so nothing is truncated-flagged locally.
- Setup (setup.ts): ``loadCodeAssist`` with ``metadata {ideType:
  'IDE_UNSPECIFIED', platform: 'PLATFORM_UNSPECIFIED', pluginType: 'GEMINI',
  duetProject?}``; free-tier ``onboardUser`` carries no project while the
  other tiers do; a not-yet-done ``onboardUser`` returns a long-running
  operation that must be polled through ``GET`` until ``done``.

Credential safety: the access token travels only in the ``Authorization``
header and is never logged. Transport and protocol failures carry fixed
client-side messages -- aiohttp/proxy exception text, upstream error bodies
and URLs can embed tokens or proxy credentials, so none of them reach an
exception message, a log line or a traceback (raises are unchained). Upstream
error bodies are parsed only for the allowlisted ``error.status`` marker;
their text is never echoed.

Bounded streaming: the HTTP head is classified before any body byte is
consumed; every SSE read is bounded (per-frame bytes, total stream bytes,
idle gap between chunks, optional total deadline, pre-stream error bodies).
Bounded-consumption failures surface as the shared
:class:`~app.core.clients.stream_errors.StreamIdleTimeoutError` and
:class:`~app.core.clients.stream_errors.StreamEventTooLargeError`; the typed
:class:`GeminiCodeAssistError` family covers everything else. Malformed or
non-object ``data:`` frames are skipped exactly like the reference
(``flushBuffer`` logs a content-free "Malformed JSON chunk" and continues).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any, Final

import aiohttp
from aiohttp_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError

from app.core.clients.codex import (
    CodexClient,
    CodexTransportError,
    create_codex_session,
    release_codex_response,
    require_route_or_direct_egress_opt_in,
)
from app.core.clients.http import _safe_json, lease_http_session
from app.core.clients.stream_errors import StreamEventTooLargeError, StreamIdleTimeoutError
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.types import JsonObject, JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.request_id import get_request_id
from app.core.utils.shared_future import _await_task_deferring_cancellation
from app.core.utils.sse import parse_sse_data_json

logger = logging.getLogger(__name__)

# Public Code Assist endpoint facts (google-gemini/gemini-cli,
# packages/core/src/code_assist/server.ts: CODE_ASSIST_ENDPOINT /
# CODE_ASSIST_API_VERSION / getMethodUrl / getOperationUrl).
GEMINI_CODE_ASSIST_ENDPOINT: Final[str] = "https://cloudcode-pa.googleapis.com"
GEMINI_CODE_ASSIST_API_VERSION: Final[str] = "v1internal"
GEMINI_LOAD_CODE_ASSIST_METHOD: Final[str] = "loadCodeAssist"
GEMINI_ONBOARD_USER_METHOD: Final[str] = "onboardUser"
GEMINI_GENERATE_CONTENT_METHOD: Final[str] = "generateContent"
GEMINI_STREAM_GENERATE_CONTENT_METHOD: Final[str] = "streamGenerateContent"
GEMINI_STREAM_SSE_QUERY: Final[str] = "alt=sse"

# Budgets. The non-streaming exchanges (setup + one-shot generateContent) get
# one connect-to-body budget like the sibling Google OAuth client. The SSE
# stream has no total deadline by default -- liveness is the idle gap -- but a
# caller-supplied ``total_timeout_seconds`` bounds the whole relay.
GEMINI_CODE_ASSIST_TIMEOUT_SECONDS: Final[float] = 30.0
GEMINI_SSE_IDLE_TIMEOUT_SECONDS: Final[float] = 300.0
# Per-frame and whole-stream body bounds, aligned with the Grok relay's
# ceilings: the frame cap bounds memory, the stream cap bounds an endless
# trickle of small frames.
GEMINI_MAX_FRAME_BYTES: Final[int] = 16 * 1024 * 1024
GEMINI_MAX_STREAM_BYTES: Final[int] = 1024 * 1024 * 1024
# Pre-stream (error / non-SSE) response bodies are tiny; anything larger is
# read truncated and never echoed anyway.
GEMINI_ERROR_BODY_MAX_BYTES: Final[int] = 65536
# LRO polling cadence and deadline (setup.ts polls every 5s until done).
GEMINI_OPERATION_POLL_INTERVAL_SECONDS: Final[float] = 5.0
GEMINI_OPERATION_POLL_TIMEOUT_SECONDS: Final[float] = 300.0

_SSE_READ_CHUNK_SIZE: Final[int] = 16 * 1024
# A CR/LF pair that closes one line can straddle a chunk boundary by one byte.
_SSE_SEPARATOR_OVERLAP: Final[int] = 3

# Fixed credential-safe failure codes (mirrors the Grok client family).
GEMINI_TRANSPORT_ERROR_CODE: Final[str] = "transport_error"
INVALID_REQUEST_CODE: Final[str] = "invalid_request"
INVALID_RESPONSE_CODE: Final[str] = "invalid_response"
STREAM_LIMIT_CODE: Final[str] = "stream_limit_exceeded"
DEADLINE_CODE: Final[str] = "deadline_exceeded"
OPERATION_TIMEOUT_CODE: Final[str] = "operation_timeout"
OPERATION_FAILED_CODE: Final[str] = "operation_failed"

GEMINI_TRANSPORT_ERROR_MESSAGE: Final[str] = (
    "Could not reach the Gemini Code Assist endpoint; check network/proxy egress"
)
GEMINI_TOKEN_REQUIRED_MESSAGE: Final[str] = "Gemini Code Assist serving requires an access token"
GEMINI_PAYLOAD_TYPE_MESSAGE: Final[str] = "Gemini Code Assist payload must be a JSON object"
GEMINI_PAYLOAD_JSON_MESSAGE: Final[str] = "Gemini Code Assist payload is not valid JSON"
GEMINI_OPERATION_NAME_REQUIRED_MESSAGE: Final[str] = "Gemini Code Assist operation polling requires an operation name"
GEMINI_NON_SSE_MESSAGE: Final[str] = "Gemini Code Assist upstream returned a non-SSE response"
GEMINI_STREAM_LIMIT_MESSAGE: Final[str] = "Gemini Code Assist stream exceeded the total response size limit"
GEMINI_DEADLINE_MESSAGE: Final[str] = "Gemini Code Assist stream exceeded the total deadline"
GEMINI_OPERATION_TIMEOUT_MESSAGE: Final[str] = (
    "Gemini Code Assist onboarding operation did not complete within the polling deadline"
)
GEMINI_OPERATION_FAILED_MESSAGE: Final[str] = "Gemini Code Assist onboarding operation ended with an error"
GEMINI_GENERIC_ERROR_MESSAGE: Final[str] = "Gemini upstream request failed"

# Fixed messages for the classified upstream rejections. Bodies are never
# echoed: a buggy or hostile endpoint could reflect credentials, and the
# distinct codes below are what callers branch on.
GEMINI_ERROR_MESSAGES: Final[dict[str, str]] = {
    "invalid_credentials": "Gemini credentials were rejected by the upstream",
    "credential_forbidden": "Gemini credentials are not allowed for this request",
    "quota_exhausted": "The Gemini account quota is exhausted",
    "rate_limited": "The Gemini upstream rate limit was hit",
}

# Allowlisted gRPC status markers inside ``error.status`` that refine a 429
# into quota exhaustion. The surrounding body text stays unechoed.
_GEMINI_QUOTA_STATUS_MARKER: Final[str] = "RESOURCE_EXHAUSTED"


class GeminiCodeAssistError(Exception):
    """Credential-safe failure of one Gemini Code Assist exchange.

    ``message`` is a fixed client-side string: upstream body text, frame
    payloads, URLs and token values are never carried. ``code`` is the
    classified failure (allowlisted status mapping, status fallback, or a
    module failure code). ``status_code`` preserves the HTTP status when one
    was received.
    """

    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class GeminiCodeAssistUpstreamError(GeminiCodeAssistError):
    """Failure before any event was relayed (request, transport, HTTP status)."""


class GeminiCodeAssistStreamError(GeminiCodeAssistError):
    """Failure after the SSE stream started: mid-stream transport loss, size or deadline
    bounds, and a non-SSE success head."""


@dataclass(frozen=True, slots=True)
class GeminiUsageMetadata:
    """Strictly extracted ``usageMetadata`` counts; absent fields stay ``None``."""

    prompt_token_count: int | None = None
    candidates_token_count: int | None = None
    total_token_count: int | None = None
    thoughts_token_count: int | None = None
    cached_content_token_count: int | None = None
    tool_use_prompt_token_count: int | None = None


@dataclass(frozen=True, slots=True)
class GeminiCodeAssistResponse:
    """Validated non-streaming generateContent envelope (converter.ts shape).

    ``payload`` is the upstream envelope verbatim; ``response`` is its
    unwrapped ``response`` object; ``usage``/``model_version``/``trace_id``
    are the strictly typed views of it. Nothing is invented: fields the
    upstream omitted stay ``None`` and unknown fields stay in ``payload``.
    """

    payload: JsonObject
    response: JsonObject
    usage: GeminiUsageMetadata | None
    model_version: str | None
    trace_id: str | None


@dataclass(frozen=True, slots=True)
class GeminiCodeAssistStreamEvent:
    """One validated SSE frame: the envelope plus its strictly typed views.

    ``response`` is ``None`` for frames the upstream sent without a
    ``response`` object (converter.ts declares it optional); the raw envelope
    stays on ``payload`` for the adapter layer.
    """

    payload: JsonObject
    response: JsonObject | None
    usage: GeminiUsageMetadata | None
    trace_id: str | None


@dataclass(frozen=True, slots=True)
class GeminiCodeAssistOperation:
    """LongRunningOperation proto JSON (setup.ts / onboardUser shape).

    ``done`` is the proto default ``False`` when the upstream omitted the
    field. ``error`` keeps the raw status proto object so the adapter can
    branch on its ``code``/``status`` fields; its message text is never
    echoed into errors or logs.
    """

    name: str | None
    done: bool
    response: JsonObject | None
    error: JsonObject | None
    payload: JsonObject


def usage_metadata_from_response(response: Mapping[str, JsonValue] | None) -> GeminiUsageMetadata | None:
    """Extract the strictly typed usage counts of a Code Assist response object.

    Only the well-known ``usageMetadata`` integer fields are read; booleans,
    strings and nested junk are ignored (``None``), and everything the
    upstream sent stays reachable through the raw payload. ``None`` when the
    response carries no ``usageMetadata`` object at all.
    """
    if response is None:
        return None
    raw = response.get("usageMetadata")
    if not isinstance(raw, Mapping):
        return None
    return GeminiUsageMetadata(
        prompt_token_count=_strict_int(raw.get("promptTokenCount")),
        candidates_token_count=_strict_int(raw.get("candidatesTokenCount")),
        total_token_count=_strict_int(raw.get("totalTokenCount")),
        thoughts_token_count=_strict_int(raw.get("thoughtsTokenCount")),
        cached_content_token_count=_strict_int(raw.get("cachedContentTokenCount")),
        tool_use_prompt_token_count=_strict_int(raw.get("toolUsePromptTokenCount")),
    )


def code_assist_response_from_payload(payload: JsonObject) -> GeminiCodeAssistResponse:
    """Validate one non-streaming generateContent envelope.

    The upstream must have wrapped the result in a ``response`` object
    (converter.ts ``CaGenerateContentResponse``); a missing or non-object
    ``response`` is an ``invalid_response`` failure, not an invented empty one.
    """
    response = payload.get("response")
    if not isinstance(response, Mapping):
        raise GeminiCodeAssistUpstreamError(INVALID_RESPONSE_CODE, "Gemini Code Assist response invalid")
    return GeminiCodeAssistResponse(
        payload=payload,
        response=response,
        usage=usage_metadata_from_response(response),
        model_version=_strict_str(response.get("modelVersion")),
        trace_id=_strict_str(payload.get("traceId")),
    )


def code_assist_stream_event_from_payload(payload: JsonObject) -> GeminiCodeAssistStreamEvent:
    """Validate one SSE frame envelope; ``response`` may legitimately be absent."""
    response = payload.get("response")
    typed_response = response if isinstance(response, Mapping) else None
    return GeminiCodeAssistStreamEvent(
        payload=payload,
        response=typed_response,
        usage=usage_metadata_from_response(typed_response),
        trace_id=_strict_str(payload.get("traceId")),
    )


def code_assist_operation_from_payload(payload: JsonObject) -> GeminiCodeAssistOperation:
    """Validate one LongRunningOperation envelope with strict field reads."""
    response = payload.get("response")
    error = payload.get("error")
    return GeminiCodeAssistOperation(
        name=_strict_str(payload.get("name")),
        done=bool(payload.get("done")) if isinstance(payload.get("done"), bool) else False,
        response=response if isinstance(response, Mapping) else None,
        error=error if isinstance(error, Mapping) else None,
        payload=payload,
    )


def build_code_assist_headers(access_token: str, *, accept_sse: bool = False) -> dict[str, str]:
    """Headers for one Code Assist request: OAuth bearer plus JSON/SSE media types."""
    headers: dict[str, str] = {
        "Authorization": f"Bearer {access_token.strip()}",
        "Content-Type": "application/json",
    }
    if accept_sse:
        headers["Accept"] = "text/event-stream"
    request_id = get_request_id()
    if request_id:
        headers["x-request-id"] = request_id
    return headers


def base_code_assist_url(base_url: str | None = None) -> str:
    """``{endpoint}/{api_version}`` (server.ts ``getBaseUrl``) or the caller override."""
    if base_url is not None:
        return base_url.rstrip("/")
    return f"{GEMINI_CODE_ASSIST_ENDPOINT.rstrip('/')}/{GEMINI_CODE_ASSIST_API_VERSION}"


def code_assist_method_url(method: str, base_url: str | None = None) -> str:
    """``{base}:{method}`` (server.ts ``getMethodUrl``)."""
    return f"{base_code_assist_url(base_url)}:{method}"


def code_assist_stream_url(base_url: str | None = None) -> str:
    """``{base}:streamGenerateContent?alt=sse`` (server.ts ``requestStreamingPost``)."""
    return f"{base_code_assist_url(base_url)}:{GEMINI_STREAM_GENERATE_CONTENT_METHOD}?{GEMINI_STREAM_SSE_QUERY}"


def code_assist_operation_url(name: str, base_url: str | None = None) -> str:
    """``{base}/{operation_name}`` (server.ts ``getOperationUrl``)."""
    return f"{base_code_assist_url(base_url)}/{name.lstrip('/')}"


async def load_code_assist(
    payload: Mapping[str, JsonValue],
    *,
    access_token: str,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> JsonObject:
    """POST one pre-built ``loadCodeAssist`` request and return its proto JSON.

    The response mapping (tiers, project, eligibility) stays the adapter's
    job; this layer only proves the body is a JSON object.
    """
    body = _json_body(payload)
    status, data = await _send_json(
        "POST",
        code_assist_method_url(GEMINI_LOAD_CODE_ASSIST_METHOD, base_url),
        body=body,
        access_token=access_token,
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
        operation="Gemini Code Assist loadCodeAssist",
    )
    return _json_object_result(status, data, "Gemini Code Assist loadCodeAssist response invalid")


async def onboard_user(
    payload: Mapping[str, JsonValue],
    *,
    access_token: str,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> GeminiCodeAssistOperation:
    """POST one pre-built ``onboardUser`` request and map its LRO envelope.

    Free-tier requests carry no project; the other tiers do (setup.ts). The
    caller decides whether to poll the returned operation.
    """
    body = _json_body(payload)
    status, data = await _send_json(
        "POST",
        code_assist_method_url(GEMINI_ONBOARD_USER_METHOD, base_url),
        body=body,
        access_token=access_token,
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
        operation="Gemini Code Assist onboardUser",
    )
    return _operation_result(status, data, "Gemini Code Assist onboardUser response invalid")


async def get_code_assist_operation(
    name: str,
    *,
    access_token: str,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> GeminiCodeAssistOperation:
    """Fetch one LRO operation state with ``GET {base}/{name}``."""
    if not name.strip():
        raise GeminiCodeAssistUpstreamError(INVALID_REQUEST_CODE, GEMINI_OPERATION_NAME_REQUIRED_MESSAGE)
    status, data = await _send_json(
        "GET",
        code_assist_operation_url(name, base_url),
        body=None,
        access_token=access_token,
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
        operation="Gemini Code Assist operation polling",
    )
    return _operation_result(status, data, "Gemini Code Assist operation response invalid")


async def await_code_assist_operation(
    name: str,
    *,
    access_token: str,
    base_url: str | None = None,
    poll_interval_seconds: float | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
    scheduler: Scheduler | None = None,
    clock: Clock | None = None,
) -> GeminiCodeAssistOperation:
    """Poll an onboarding LRO until ``done``, bounded by a total deadline.

    Mirrors setup.ts: sleep ``poll_interval_seconds`` between ``GET`` polls,
    stop at ``done``. A terminal operation carrying an ``error`` status proto
    fails as ``operation_failed`` (its text is never echoed); exceeding the
    deadline fails as ``operation_timeout``. Each poll is individually
    bounded by the request timeout.
    """
    if not name.strip():
        raise GeminiCodeAssistUpstreamError(INVALID_REQUEST_CODE, GEMINI_OPERATION_NAME_REQUIRED_MESSAGE)
    resolved_scheduler = scheduler if scheduler is not None else REAL_SCHEDULER
    resolved_clock = clock if clock is not None else REAL_CLOCK
    poll_interval = (
        poll_interval_seconds if poll_interval_seconds is not None else GEMINI_OPERATION_POLL_INTERVAL_SECONDS
    )
    total_timeout = timeout_seconds if timeout_seconds is not None else GEMINI_OPERATION_POLL_TIMEOUT_SECONDS
    if poll_interval <= 0 or total_timeout <= 0:
        raise ValueError("Gemini Code Assist operation polling budgets must be positive")
    deadline = resolved_clock.monotonic() + total_timeout
    owns_codex_client = codex_client is None
    active_codex_client = codex_client or CodexClient(create_codex_session())
    try:
        while True:
            remaining = deadline - resolved_clock.monotonic()
            if remaining <= 0:
                raise GeminiCodeAssistUpstreamError(OPERATION_TIMEOUT_CODE, GEMINI_OPERATION_TIMEOUT_MESSAGE)
            operation = await get_code_assist_operation(
                name,
                access_token=access_token,
                base_url=base_url,
                timeout_seconds=min(GEMINI_CODE_ASSIST_TIMEOUT_SECONDS, remaining),
                session=session,
                route=route,
                codex_client=active_codex_client,
                allow_direct_egress=allow_direct_egress,
            )
            if operation.done:
                if operation.error is not None:
                    raise GeminiCodeAssistUpstreamError(OPERATION_FAILED_CODE, GEMINI_OPERATION_FAILED_MESSAGE)
                return operation
            remaining = deadline - resolved_clock.monotonic()
            if remaining <= 0:
                raise GeminiCodeAssistUpstreamError(OPERATION_TIMEOUT_CODE, GEMINI_OPERATION_TIMEOUT_MESSAGE)
            await resolved_scheduler.sleep(min(poll_interval, remaining))
    finally:
        if owns_codex_client:
            await active_codex_client.close()


async def generate_content(
    payload: Mapping[str, JsonValue],
    *,
    access_token: str,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> GeminiCodeAssistResponse:
    """POST one pre-built non-streaming ``generateContent`` envelope."""
    body = _json_body(payload)
    status, data = await _send_json(
        "POST",
        code_assist_method_url(GEMINI_GENERATE_CONTENT_METHOD, base_url),
        body=body,
        access_token=access_token,
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
        operation="Gemini Code Assist generateContent",
    )
    if status >= 400:
        raise _gemini_error_from_status(status, data)
    if not isinstance(data, Mapping):
        raise GeminiCodeAssistUpstreamError(
            INVALID_RESPONSE_CODE, "Gemini Code Assist generateContent response invalid"
        )
    return code_assist_response_from_payload(data)


async def stream_generate_content(
    payload: Mapping[str, JsonValue],
    *,
    access_token: str,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    idle_timeout_seconds: float | None = None,
    total_timeout_seconds: float | None = None,
    max_frame_bytes: int | None = None,
    max_stream_bytes: int | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
    scheduler: Scheduler | None = None,
    clock: Clock | None = None,
) -> AsyncGenerator[GeminiCodeAssistStreamEvent, None]:
    """POST one pre-built envelope to ``streamGenerateContent?alt=sse`` and relay frames.

    Yields one :class:`GeminiCodeAssistStreamEvent` per JSON-object ``data:``
    frame in arrival order. The HTTP head is classified before any body byte
    is consumed (non-2xx becomes its fixed typed error; a non-SSE 200 is
    ``invalid_response``). A clean EOF is a complete stream: Code Assist SSE
    has no terminal event, and the final buffered frame is flushed at EOF like
    the reference reader. Malformed or non-object data frames are skipped.
    Bounded-consumption failures surface as :class:`StreamIdleTimeoutError`
    (idle gap), :class:`StreamEventTooLargeError` (frame/stream caps) and
    :class:`GeminiCodeAssistStreamError` (total deadline).

    Egress follows the repository policy: a resolved upstream route, or the
    shared pooled session only with ``allow_direct_egress=True``. A supplied
    ``codex_client`` stays owned by the caller; a constructed one is closed
    when the stream ends, and the upstream response is released on success,
    error, cancellation and early close alike.
    """
    if not access_token.strip():
        raise GeminiCodeAssistUpstreamError(INVALID_REQUEST_CODE, GEMINI_TOKEN_REQUIRED_MESSAGE)
    body = _json_body(payload)
    headers = build_code_assist_headers(access_token, accept_sse=True)
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="Gemini Code Assist response streaming",
    )
    url = code_assist_stream_url(base_url)
    resolved_scheduler = scheduler if scheduler is not None else REAL_SCHEDULER
    resolved_clock = clock if clock is not None else REAL_CLOCK
    idle_timeout = idle_timeout_seconds if idle_timeout_seconds is not None else GEMINI_SSE_IDLE_TIMEOUT_SECONDS
    frame_bytes_cap = max_frame_bytes if max_frame_bytes is not None else GEMINI_MAX_FRAME_BYTES
    stream_bytes_cap = max_stream_bytes if max_stream_bytes is not None else GEMINI_MAX_STREAM_BYTES
    timeout = aiohttp.ClientTimeout(
        total=None,
        sock_connect=timeout_seconds if timeout_seconds is not None else GEMINI_CODE_ASSIST_TIMEOUT_SECONDS,
        sock_read=idle_timeout,
    )
    if route is not None:
        owns_codex_client = codex_client is None
        active_codex_client = codex_client or CodexClient(create_codex_session())
        try:
            try:
                resp = await active_codex_client.request(
                    "POST",
                    url,
                    route=route,
                    headers=headers,
                    json=body,
                    buffer_response=False,
                    timeout=timeout,
                )
            except CodexTransportError as exc:
                logger.warning(
                    "Gemini Code Assist stream transport failure request_id=%s exception_type=%s",
                    get_request_id(),
                    type(exc).__name__,
                )
                raise GeminiCodeAssistUpstreamError(
                    GEMINI_TRANSPORT_ERROR_CODE, GEMINI_TRANSPORT_ERROR_MESSAGE
                ) from None
            try:
                await _classify_stream_response(resp)
                async for event in _iter_code_assist_frames(
                    resp,
                    idle_timeout_seconds=idle_timeout,
                    total_timeout_seconds=total_timeout_seconds,
                    max_frame_bytes=frame_bytes_cap,
                    max_stream_bytes=stream_bytes_cap,
                    scheduler=resolved_scheduler,
                    clock=resolved_clock,
                ):
                    yield event
            finally:
                await release_codex_response(resp)
        finally:
            if owns_codex_client:
                await active_codex_client.close()
        return
    try:
        async with lease_http_session(session) as client_session:
            async with client_session.post(url, headers=headers, json=body, timeout=timeout) as resp:
                await _classify_stream_response(resp)
                async for event in _iter_code_assist_frames(
                    resp,
                    idle_timeout_seconds=idle_timeout,
                    total_timeout_seconds=total_timeout_seconds,
                    max_frame_bytes=frame_bytes_cap,
                    max_stream_bytes=stream_bytes_cap,
                    scheduler=resolved_scheduler,
                    clock=resolved_clock,
                ):
                    yield event
    except (
        aiohttp.ClientError,
        asyncio.TimeoutError,
        ProxyConnectionError,
        ProxyError,
        ProxyTimeoutError,
    ) as exc:
        logger.warning(
            "Gemini Code Assist stream transport failure request_id=%s exception_type=%s",
            get_request_id(),
            type(exc).__name__,
        )
        # Unchained so no traceback logged further up prints transport text
        # that can embed the target URL or proxy credentials.
        raise GeminiCodeAssistUpstreamError(GEMINI_TRANSPORT_ERROR_CODE, GEMINI_TRANSPORT_ERROR_MESSAGE) from None


async def _send_json(
    method: str,
    url: str,
    *,
    body: dict[str, Any] | None,
    access_token: str,
    timeout_seconds: float | None,
    session: aiohttp.ClientSession | None,
    route: ResolvedUpstreamRoute | None,
    codex_client: CodexClient | None,
    allow_direct_egress: bool,
    operation: str,
) -> tuple[int, Any]:
    """One buffered JSON exchange over the route or direct egress."""
    if not access_token.strip():
        raise GeminiCodeAssistUpstreamError(INVALID_REQUEST_CODE, GEMINI_TOKEN_REQUIRED_MESSAGE)
    headers = build_code_assist_headers(access_token)
    require_route_or_direct_egress_opt_in(route=route, allow_direct_egress=allow_direct_egress, operation=operation)
    timeout = aiohttp.ClientTimeout(
        total=timeout_seconds if timeout_seconds is not None else GEMINI_CODE_ASSIST_TIMEOUT_SECONDS
    )
    if route is not None:
        owns_codex_client = codex_client is None
        active_codex_client = codex_client or CodexClient(create_codex_session())
        try:
            try:
                resp = await active_codex_client.request(
                    method, url, route=route, headers=headers, json=body, timeout=timeout
                )
            except CodexTransportError as exc:
                logger.warning(
                    "Gemini Code Assist transport failure request_id=%s exception_type=%s",
                    get_request_id(),
                    type(exc).__name__,
                )
                raise GeminiCodeAssistUpstreamError(
                    GEMINI_TRANSPORT_ERROR_CODE, GEMINI_TRANSPORT_ERROR_MESSAGE
                ) from None
            return _response_status(resp), await _read_response_json(resp)
        finally:
            if owns_codex_client:
                await active_codex_client.close()
    try:
        async with lease_http_session(session) as client_session:
            async with client_session.request(method, url, headers=headers, json=body, timeout=timeout) as resp:
                return resp.status, await _safe_json(resp)
    except (
        aiohttp.ClientError,
        asyncio.TimeoutError,
        ProxyConnectionError,
        ProxyError,
        ProxyTimeoutError,
    ) as exc:
        logger.warning(
            "Gemini Code Assist transport failure request_id=%s exception_type=%s",
            get_request_id(),
            type(exc).__name__,
        )
        raise GeminiCodeAssistUpstreamError(GEMINI_TRANSPORT_ERROR_CODE, GEMINI_TRANSPORT_ERROR_MESSAGE) from None


async def _classify_stream_response(resp: Any) -> None:
    """Reject anything that is not a 200 SSE response before relaying."""
    status = _response_status(resp)
    if status >= 400:
        body_text = await _read_bounded_text(resp, max_bytes=GEMINI_ERROR_BODY_MAX_BYTES)
        raise _gemini_error_from_status(status, _error_json(body_text))
    resp_headers = getattr(resp, "headers", None)
    content_type = ""
    if resp_headers is not None and hasattr(resp_headers, "get"):
        content_type = str(resp_headers.get("Content-Type", ""))
    if "text/event-stream" not in content_type.lower():
        logger.warning("Gemini Code Assist upstream returned a non-SSE response request_id=%s", get_request_id())
        raise GeminiCodeAssistStreamError(INVALID_RESPONSE_CODE, GEMINI_NON_SSE_MESSAGE, status)


def _gemini_error_from_status(status: int, data: Any) -> GeminiCodeAssistUpstreamError:
    """Map one pre-stream HTTP rejection to its fixed credential-safe error."""
    if status == 401:
        return GeminiCodeAssistUpstreamError(
            "invalid_credentials", GEMINI_ERROR_MESSAGES["invalid_credentials"], status
        )
    if status == 403:
        return GeminiCodeAssistUpstreamError(
            "credential_forbidden", GEMINI_ERROR_MESSAGES["credential_forbidden"], status
        )
    if status == 429:
        if _grpc_status(data) == _GEMINI_QUOTA_STATUS_MARKER:
            return GeminiCodeAssistUpstreamError("quota_exhausted", GEMINI_ERROR_MESSAGES["quota_exhausted"], status)
        return GeminiCodeAssistUpstreamError("rate_limited", GEMINI_ERROR_MESSAGES["rate_limited"], status)
    code = f"http_{status}" if status else INVALID_RESPONSE_CODE
    return GeminiCodeAssistUpstreamError(code, GEMINI_GENERIC_ERROR_MESSAGE, status)


def _grpc_status(data: Any) -> str | None:
    """Allowlisted ``error.status`` marker of a Google error body, else ``None``."""
    if not isinstance(data, Mapping):
        return None
    error = data.get("error")
    if not isinstance(error, Mapping):
        return None
    status = error.get("status")
    return status if isinstance(status, str) and status else None


def _error_json(body_text: str) -> Any:
    """Parse the bounded error body once for the ``error.status`` marker."""
    try:
        return json.loads(body_text)
    except (json.JSONDecodeError, ValueError):
        return None


def _json_body(payload: Mapping[str, JsonValue]) -> dict[str, Any]:
    """Shallow-copy and JSON-proof one pre-built request envelope."""
    if not isinstance(payload, Mapping):
        raise ValueError(GEMINI_PAYLOAD_TYPE_MESSAGE)
    body = dict(payload)
    try:
        json.dumps(body)
    except (TypeError, ValueError):
        raise ValueError(GEMINI_PAYLOAD_JSON_MESSAGE) from None
    return body


def _json_object_result(status: int, data: Any, invalid_message: str) -> JsonObject:
    if status >= 400:
        raise _gemini_error_from_status(status, data)
    if not isinstance(data, Mapping):
        raise GeminiCodeAssistUpstreamError(INVALID_RESPONSE_CODE, invalid_message)
    return data


def _operation_result(status: int, data: Any, invalid_message: str) -> GeminiCodeAssistOperation:
    if status >= 400:
        raise _gemini_error_from_status(status, data)
    if not isinstance(data, Mapping):
        raise GeminiCodeAssistUpstreamError(INVALID_RESPONSE_CODE, invalid_message)
    return code_assist_operation_from_payload(data)


async def _iter_code_assist_frames(
    resp: Any,
    *,
    idle_timeout_seconds: float,
    total_timeout_seconds: float | None,
    max_frame_bytes: int,
    max_stream_bytes: int,
    scheduler: Scheduler,
    clock: Clock,
) -> AsyncGenerator[GeminiCodeAssistStreamEvent, None]:
    """Relay bounded SSE frames from one open Code Assist response.

    Byte framing follows the SSE spec (CR / LF / CRLF line endings,
    blank-line separated events) with the straddle-safe scan the Grok relay
    uses. Comment-only, ``id:``-only, ``[DONE]`` and non-object data blocks
    are skipped. A mid-stream transport loss surfaces as the fixed
    ``transport_error`` stream failure, mirroring the Grok relay. At EOF the
    final buffered frame is flushed even without a trailing blank line (the
    reference reader does the same), and a clean EOF is a complete stream --
    Code Assist SSE declares no terminal event.
    """
    deadline = clock.monotonic() + total_timeout_seconds if total_timeout_seconds is not None else None
    try:
        buffer = bytearray()
        scanned = 0
        total_bytes = 0
        chunk_iterator = _chunk_iterator(resp)
        while True:
            next_chunk = asyncio.ensure_future(_next_chunk(chunk_iterator))
            try:
                budget = idle_timeout_seconds
                if deadline is not None:
                    budget = min(budget, deadline - clock.monotonic())
                chunk = await scheduler.wait_for(next_chunk, timeout=max(budget, 0.0))
            except asyncio.TimeoutError:
                if deadline is not None and clock.monotonic() >= deadline:
                    raise GeminiCodeAssistStreamError(DEADLINE_CODE, GEMINI_DEADLINE_MESSAGE) from None
                raise StreamIdleTimeoutError() from None
            except StopAsyncIteration:
                break
            except asyncio.CancelledError:
                # A level-cancelled consumer scope re-cancels its host task on
                # every loop iteration; the deferring wait keeps that cascade
                # out of the chunk task (mirrors the Grok relay's helper).
                next_chunk.cancel()
                try:
                    await _await_task_deferring_cancellation(next_chunk)
                except asyncio.CancelledError:
                    pass
                raise
            if not chunk:
                continue
            total_bytes += len(chunk)
            if total_bytes > max_stream_bytes:
                raise StreamEventTooLargeError(
                    total_bytes,
                    max_stream_bytes,
                    message=f"SSE stream exceeded {max_stream_bytes} bytes (received {total_bytes} bytes)",
                )
            buffer.extend(chunk)
            while True:
                separator = _find_sse_separator(buffer, max(0, scanned - _SSE_SEPARATOR_OVERLAP))
                if separator is None:
                    scanned = len(buffer)
                    if len(buffer) > max_frame_bytes:
                        raise StreamEventTooLargeError(len(buffer), max_frame_bytes)
                    break
                index, separator_len = separator
                event_end = index + separator_len
                raw_frame = bytes(buffer[:event_end])
                del buffer[:event_end]
                scanned = 0
                if len(raw_frame) > max_frame_bytes:
                    raise StreamEventTooLargeError(len(raw_frame), max_frame_bytes)
                event = _frame_from_block(raw_frame)
                if event is None:
                    continue
                yield event
        # The reference reader flushes a final buffered frame that the stream
        # ended without a trailing blank line; its length was already bounded
        # by the per-frame cap above.
        remainder = bytes(buffer)
        if remainder.strip():
            event = _frame_from_block(remainder)
            if event is not None:
                yield event
    except asyncio.TimeoutError:
        # sock_read-level timeout from the transport itself: an idle stream.
        raise StreamIdleTimeoutError() from None
    except (
        aiohttp.ClientError,
        ProxyConnectionError,
        ProxyError,
        ProxyTimeoutError,
    ) as exc:
        logger.warning(
            "Gemini Code Assist stream read failure request_id=%s exception_type=%s",
            get_request_id(),
            type(exc).__name__,
        )
        raise GeminiCodeAssistStreamError(GEMINI_TRANSPORT_ERROR_CODE, GEMINI_TRANSPORT_ERROR_MESSAGE) from None


def _frame_from_block(raw_frame: bytes) -> GeminiCodeAssistStreamEvent | None:
    """Parse one SSE block; comment-only and non-object/malformed data is skipped."""
    text = raw_frame.decode("utf-8", errors="replace")
    payload = parse_sse_data_json(text)
    if payload is None:
        return None
    return code_assist_stream_event_from_payload(payload)


def _chunk_iterator(resp: Any) -> AsyncIterator[bytes]:
    """One chunk iterator per stream: ``iter_chunked`` restarts from zero on each call."""
    content = getattr(resp, "content", None)
    if content is not None and hasattr(content, "iter_chunked"):
        return content.iter_chunked(_SSE_READ_CHUNK_SIZE).__aiter__()
    raise GeminiCodeAssistStreamError(GEMINI_TRANSPORT_ERROR_CODE, GEMINI_TRANSPORT_ERROR_MESSAGE)


async def _next_chunk(iterator: AsyncIterator[bytes]) -> bytes:
    return await iterator.__anext__()


def _sse_line_ending_len(buffer: bytes | bytearray, index: int) -> int | None:
    """Length of the SSE line ending at ``index`` (CR, LF, or CRLF), else ``None``."""
    if index >= len(buffer):
        return None
    if buffer[index] == 0x0D:
        if index + 1 < len(buffer) and buffer[index + 1] == 0x0A:
            return 2
        return 1
    if buffer[index] == 0x0A:
        return 1
    return None


def _find_sse_separator(buffer: bytes | bytearray, start: int = 0) -> tuple[int, int] | None:
    """Earliest blank-line separator (two consecutive line endings) at or after ``start``.

    Returns ``(index, separator_length)``. Candidates come from C-level
    ``bytes.find``; only candidate positions classify the ending pair, so the
    scan stays linear.
    """
    length = len(buffer)
    index = max(0, start)
    cr = -2
    lf = -2
    while index < length:
        if cr != -1 and cr < index:
            cr = buffer.find(b"\r", index)
        if lf != -1 and lf < index:
            lf = buffer.find(b"\n", index)
        if cr == -1:
            candidate = lf
        elif lf == -1:
            candidate = cr
        else:
            candidate = cr if cr < lf else lf
        if candidate == -1:
            return None
        if buffer[candidate] == 0x0D and candidate + 1 < length and buffer[candidate + 1] == 0x0A:
            first = 2
        else:
            first = 1
        second = _sse_line_ending_len(buffer, candidate + first)
        if second is not None:
            return (candidate, first + second)
        index = candidate + first
    return None


async def _read_bounded_text(resp: Any, *, max_bytes: int) -> str:
    """Read a pre-stream response body capped at ``max_bytes`` (truncated, not unbounded)."""
    content = getattr(resp, "content", None)
    raw: bytes | None = None
    if content is not None and hasattr(content, "read"):
        try:
            raw = bytes(await content.read(max_bytes + 1))
        except TypeError:
            raw = bytes(await content.read())
    elif isinstance(content, (bytes, bytearray)):
        raw = bytes(content)
    if raw is None:
        read = getattr(resp, "read", None)
        if callable(read):
            result = read()
            if asyncio.iscoroutine(result):
                result = await result
            if isinstance(result, (bytes, bytearray)):
                raw = bytes(result)
            else:
                raw = str(result).encode("utf-8", errors="replace")
    if raw is None:
        return ""
    return raw[:max_bytes].decode("utf-8", errors="replace")


def _response_status(resp: Any) -> int:
    return int(getattr(resp, "status_code", getattr(resp, "status", 0)) or 0)


async def _read_response_json(resp: Any) -> Any:
    """Duck-typed body read across aiohttp, buffered and fake responses."""
    json_method = getattr(resp, "json", None)
    try:
        if callable(json_method):
            data = json_method()
            if hasattr(data, "__await__"):
                data = await data
        else:
            text = getattr(resp, "text", "")
            data = json.loads(text)
    except Exception:
        return {}
    return data


def _strict_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _strict_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


__all__ = [
    "DEADLINE_CODE",
    "GeminiCodeAssistError",
    "GeminiCodeAssistOperation",
    "GeminiCodeAssistResponse",
    "GeminiCodeAssistStreamError",
    "GeminiCodeAssistStreamEvent",
    "GeminiCodeAssistUpstreamError",
    "GeminiUsageMetadata",
    "GEMINI_CODE_ASSIST_API_VERSION",
    "GEMINI_CODE_ASSIST_ENDPOINT",
    "GEMINI_CODE_ASSIST_TIMEOUT_SECONDS",
    "GEMINI_ERROR_BODY_MAX_BYTES",
    "GEMINI_ERROR_MESSAGES",
    "GEMINI_GENERIC_ERROR_MESSAGE",
    "GEMINI_MAX_FRAME_BYTES",
    "GEMINI_MAX_STREAM_BYTES",
    "GEMINI_OPERATION_POLL_INTERVAL_SECONDS",
    "GEMINI_OPERATION_POLL_TIMEOUT_SECONDS",
    "GEMINI_SSE_IDLE_TIMEOUT_SECONDS",
    "GEMINI_TRANSPORT_ERROR_CODE",
    "GEMINI_TRANSPORT_ERROR_MESSAGE",
    "INVALID_REQUEST_CODE",
    "INVALID_RESPONSE_CODE",
    "OPERATION_FAILED_CODE",
    "OPERATION_TIMEOUT_CODE",
    "STREAM_LIMIT_CODE",
    "await_code_assist_operation",
    "base_code_assist_url",
    "build_code_assist_headers",
    "code_assist_method_url",
    "code_assist_operation_from_payload",
    "code_assist_operation_url",
    "code_assist_response_from_payload",
    "code_assist_stream_event_from_payload",
    "code_assist_stream_url",
    "generate_content",
    "get_code_assist_operation",
    "load_code_assist",
    "onboard_user",
    "stream_generate_content",
    "usage_metadata_from_response",
]
