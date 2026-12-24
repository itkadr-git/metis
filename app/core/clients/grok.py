"""Isolated Grok subscription serving client: SSE relay over the Grok CLI chat proxy.

Serving-side counterpart of :mod:`app.core.clients.xai_oauth`: the OAuth client
obtains the credentials, this module spends them. It POSTs one Responses-API
payload to ``https://cli-chat-proxy.grok.com/v1/responses`` over HTTP SSE and
relays the upstream event stream, with no account selection, routing,
persistence or dashboard surface. Public wire facts only: the endpoint, the
pinned public Grok CLI identity headers, and the status-code semantics.

Provider boundary: CodexLB speaks the full OpenAI Responses request shape, but
the Grok chat proxy rejects a few OpenAI-only fields. The unsupported fields
(``previous_response_id``, ``stream_options``, ``safety_identifier``,
``prompt_cache_retention``) are stripped from a copy of the payload here and
nowhere else -- upstream CodexLB routes still carry them. Response events and
usage are relayed untouched: every JSON SSE event is yielded with its event
type, and usage stays extractable from the terminal ``response.completed``
event.

Bounded streaming: every body read is bounded (per-event bytes, total stream
bytes, idle gap between chunks, pre-stream error bodies), and a stream that
ends without a terminal event fails as ``stream_truncated`` -- a truncated
relay is never completed locally with an invented ``response.completed`` or
``response.failed`` event. Terminal events are recognized from the SSE
``event:`` header or from the payload ``type`` alone (a typeless
``{"error": {...}}`` record is the ``error`` terminal too), and the relay
stops at the first terminal: bytes after it are never read.

Credential safety: token values are never logged. Transport failures map to a
fixed, credential-free message (aiohttp and proxy exception text can embed
URLs and proxy credentials), and upstream error bodies are never echoed into
messages because a buggy or hostile endpoint could reflect credentials; only
the fixed per-status message and the status code surface.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from dataclasses import dataclass, replace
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
from app.core.clients.http import lease_http_session
from app.core.clients.stream_errors import StreamEventTooLargeError, StreamIdleTimeoutError
from app.core.types import JsonObject, JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.request_id import get_request_id
from app.core.utils.shared_future import _await_task_deferring_cancellation
from app.core.utils.sse import extract_sse_event_type, parse_sse_data_json

logger = logging.getLogger(__name__)

# Public Grok CLI chat-proxy facts. The subscription free-usage quota lives on
# this host (api.x.ai is the paid API), so serving traffic must target it.
GROK_CLI_CHAT_PROXY_BASE_URL: Final[str] = "https://cli-chat-proxy.grok.com/v1"
GROK_RESPONSES_PATH: Final[str] = "/responses"

# Pinned public Grok CLI identity. The chat proxy verifies the official client
# by these headers and answers HTTP 426 when the reported version is below its
# floor. If xAI raises the floor, the fix is this constants block.
GROK_CLI_TOKEN_AUTH: Final[str] = "xai-grok-cli"
GROK_CLI_CLIENT_IDENTIFIER: Final[str] = "grok-shell"
GROK_CLI_CLIENT_VERSION: Final[str] = "1.0.13"
GROK_CLI_USER_AGENT: Final[str] = "xai-grok-cli/1.0.13"

_GROK_MODELS_URL: Final[str] = f"{GROK_CLI_CHAT_PROXY_BASE_URL}/models"
_GROK_CATALOG_TIMEOUT_SECONDS: Final[float] = 15.0
_GROK_CATALOG_MAX_BYTES: Final[int] = 2 * 1024 * 1024
_GROK_CATALOG_MAX_ROWS: Final[int] = 1024
_GROK_CATALOG_CHUNK_SIZE: Final[int] = 8192
_GROK_CATALOG_MAX_LABEL: Final[int] = 128
_GROK_CATALOG_MAX_TOKENS: Final[int] = 2**31 - 1
_GROK_MODEL_SLUG = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9])?")
_GROK_MEDIA_SLUG = re.compile(r"(?:^|[._-])(?:imagine|images?|video|audio|speech|tts|stt)(?:[._-]|$)", re.I)
_GROK_REASONING_EFFORTS: Final[frozenset[str]] = frozenset({"none", "minimal", "low", "medium", "high", "xhigh"})
_GROK_INVALID_CATALOG_MESSAGE: Final[str] = "Grok model catalog response is invalid"
_GROK_EMPTY_CATALOG_MESSAGE: Final[str] = "Grok model catalog is empty"

# Connect budget for opening the SSE response. The stream itself is not under
# a total deadline; liveness is the idle gap below.
GROK_CONNECT_TIMEOUT_SECONDS: Final[float] = 15.0
GROK_STREAM_IDLE_TIMEOUT_SECONDS: Final[float] = 300.0
# Per-event and whole-stream body bounds. Aligned with the Codex relay's
# per-event ceiling; the stream cap is generous but finite.
GROK_MAX_EVENT_BYTES: Final[int] = 16 * 1024 * 1024
GROK_MAX_STREAM_BYTES: Final[int] = 1024 * 1024 * 1024
# Pre-stream (error / non-SSE) response bodies are tiny; anything larger is
# read truncated and never echoed anyway.
GROK_ERROR_BODY_MAX_BYTES: Final[int] = 65536

_SSE_READ_CHUNK_SIZE: Final[int] = 16 * 1024
# A CR/LF pair that closes one line can straddle a chunk boundary by one byte.
_SSE_SEPARATOR_OVERLAP: Final[int] = 3

# Fixed credential-free transport error, shared shape with the OAuth client.
GROK_TRANSPORT_ERROR_CODE: Final[str] = "transport_error"
GROK_TRANSPORT_ERROR_MESSAGE: Final[str] = "Could not reach the Grok chat proxy; check network/proxy egress"

INVALID_RESPONSE_CODE: Final[str] = "invalid_response"
GROK_NON_SSE_MESSAGE: Final[str] = "Grok upstream returned a non-SSE response"
INVALID_REQUEST_CODE: Final[str] = "invalid_request"
GROK_TOKEN_REQUIRED_MESSAGE: Final[str] = "Grok response streaming requires an access token"
GROK_PAYLOAD_TYPE_MESSAGE: Final[str] = "Grok response payload must be a JSON object"
STREAM_TRUNCATED_CODE: Final[str] = "stream_truncated"
GROK_STREAM_TRUNCATED_MESSAGE: Final[str] = "Grok upstream closed the stream before a terminal event"

# Fixed messages for the classified upstream rejections. Bodies are never
# echoed: a buggy or hostile endpoint could reflect credentials, and the
# distinct codes below are what callers branch on.
GROK_ERROR_MESSAGES: Final[dict[str, str]] = {
    "invalid_credentials": "Grok credentials were rejected by the upstream",
    "credential_forbidden": "Grok credentials are not allowed for this request",
    "payment_required": "Grok credits are exhausted; a Grok subscription or credits are required",
    "client_version_outdated": "The pinned Grok CLI client version was rejected as outdated",
    "free_usage_exhausted": "The Grok account free usage is exhausted",
    "rate_limited": "The Grok upstream rate limit was hit",
}
GROK_GENERIC_ERROR_MESSAGE: Final[str] = "Grok upstream request failed"

# Terminal Responses-API stream events, matched against the SSE ``event:``
# header or the payload ``type`` alone. A stream that stops before one of
# these (or before an ``error`` event) was truncated, not completed.
GROK_TERMINAL_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {"response.completed", "response.failed", "response.incomplete", "error"}
)

# Case-insensitive markers of the free-usage-exhausted 429 body, distinct from
# a transient rate limit. The body itself is never surfaced.
GROK_FREE_USAGE_MARKERS: Final[tuple[str, ...]] = ("free-usage-exhausted", "free usage", "tokens (actual/limit)")

# OpenAI-only Responses fields the Grok chat proxy does not accept. Stripped
# only at this provider boundary (see module docstring).
GROK_UNSUPPORTED_REQUEST_FIELDS: Final[frozenset[str]] = frozenset(
    {"previous_response_id", "prompt_cache_retention", "safety_identifier", "stream_options"}
)


class GrokClientError(Exception):
    """Credential-safe failure of one Grok serving exchange.

    ``message`` is a fixed client-side string; upstream text is never carried.
    ``code`` is the classified failure (allowlisted status mapping, status
    fallback, or stream failure); ``status_code`` preserves the HTTP status
    when one was received.
    """

    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class GrokUpstreamError(GrokClientError):
    """Failure before any event was relayed (request, transport, HTTP status)."""


class GrokStreamError(GrokClientError):
    """Failure after the SSE stream started: truncation or mid-stream transport loss."""


@dataclass(frozen=True, slots=True)
class GrokStreamEvent:
    """One relayed upstream SSE event.

    ``event_type`` is the SSE ``event:`` field when present, ``payload`` the
    parsed JSON object of the ``data:`` field. Comment-only and non-object
    data blocks are skipped, not fabricated.
    """

    event_type: str | None
    payload: JsonObject


@dataclass(frozen=True, slots=True)
class GrokModelInfo:
    model: str
    display_name: str
    context_window: int | None = None
    max_output_tokens: int | None = None
    reasoning_efforts: tuple[str, ...] = ()
    supports_parallel_tool_calls: bool = False


_REGEX_ESCAPE = re.compile(r"\\([pP]\{[^{}]+\})|\\[\s\S]")
_SCHEMA_MAP_KEYWORDS = frozenset(
    {"$defs", "definitions", "properties", "patternProperties", "dependentSchemas", "dependencies"}
)
_SCHEMA_CHILD_KEYWORDS = frozenset(
    {
        "additionalItems",
        "additionalProperties",
        "allOf",
        "anyOf",
        "contains",
        "contentSchema",
        "else",
        "if",
        "items",
        "not",
        "oneOf",
        "prefixItems",
        "propertyNames",
        "then",
        "unevaluatedItems",
        "unevaluatedProperties",
    }
)


def _has_unsupported_pattern(schema: JsonValue) -> bool:
    pending = [schema]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, list):
            pending.extend(current)
        elif isinstance(current, Mapping):
            pattern = current.get("pattern")
            if isinstance(pattern, str) and any(match[1] for match in _REGEX_ESCAPE.finditer(pattern)):
                return True
            for key, value in current.items():
                if key in _SCHEMA_MAP_KEYWORDS and isinstance(value, Mapping):
                    pending.extend(value.values())
                elif key in _SCHEMA_CHILD_KEYWORDS:
                    pending.append(value)
    return False


_SCHEMA_RELAXED_FIELDS = frozenset({"type", "title", "description", "enum", "const", "default", "examples"})


def _grok_relaxed_schema(schema: JsonValue) -> JsonValue:
    if isinstance(schema, list):
        return [_grok_relaxed_schema(child) for child in schema]
    if not isinstance(schema, Mapping):
        return schema
    if any(key in schema for key in ("$ref", "$dynamicRef", "$recursiveRef")):
        return {}
    result = {key: schema[key] for key in _SCHEMA_RELAXED_FIELDS if key in schema}
    properties = schema.get("properties")
    if isinstance(properties, Mapping):
        result["properties"] = {name: _grok_relaxed_schema(child) for name, child in properties.items()}
    return result


def _grok_tools(tools: JsonValue) -> JsonValue:
    if not isinstance(tools, list):
        return tools
    result: list[JsonValue] = []
    for tool in tools:
        if isinstance(tool, Mapping):
            if tool.get("type") == "function" and "parameters" in tool:
                parameters = tool["parameters"]
                tool = {
                    **tool,
                    "parameters": (
                        _grok_relaxed_schema(parameters) if _has_unsupported_pattern(parameters) else parameters
                    ),
                }
            elif tool.get("type") == "namespace" and "tools" in tool:
                tool = {**tool, "tools": _grok_tools(tool["tools"])}
        result.append(tool)
    return result


def strip_unsupported_grok_request_fields(payload: Mapping[str, JsonValue]) -> JsonObject:
    """Shape a Grok chat proxy request without mutating the submitted payload."""
    if not isinstance(payload, Mapping):
        raise ValueError(GROK_PAYLOAD_TYPE_MESSAGE)
    body = dict(payload)
    for field in GROK_UNSUPPORTED_REQUEST_FIELDS:
        body.pop(field, None)
    if "tools" in body:
        body["tools"] = _grok_tools(body["tools"])
    if isinstance(items := body.get("input"), list):
        body["input"] = [
            {**item, "tools": _grok_tools(item["tools"])}
            if isinstance(item, Mapping)
            and item.get("type") in ("additional_tools", "tool_search_output")
            and "tools" in item
            else item
            for item in items
        ]
    return body


def build_grok_request_headers(access_token: str) -> dict[str, str]:
    """Headers for one Grok CLI chat-proxy request: OAuth bearer plus the
    pinned public Grok CLI identity headers the endpoint requires."""
    headers: dict[str, str] = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
        "User-Agent": GROK_CLI_USER_AGENT,
        "X-XAI-Token-Auth": GROK_CLI_TOKEN_AUTH,
        "x-grok-client-version": GROK_CLI_CLIENT_VERSION,
        "x-grok-client-identifier": GROK_CLI_CLIENT_IDENTIFIER,
    }
    request_id = get_request_id()
    if request_id:
        headers["x-request-id"] = request_id
    return headers


def grok_usage_from_event(payload: JsonObject) -> JsonObject | None:
    """Return the usage object of a Responses event, else ``None``.

    Covers both shapes the Responses API uses: a top-level ``usage`` field and
    the ``response.usage`` block of ``response.completed``. The object is
    returned as-is (provider fields preserved), never copied or re-typed.
    """
    usage = payload.get("usage")
    if isinstance(usage, dict):
        return usage
    response = payload.get("response")
    if isinstance(response, dict):
        usage = response.get("usage")
        if isinstance(usage, dict):
            return usage
    return None


async def list_grok_models(
    *,
    access_token: str,
    route: ResolvedUpstreamRoute | None = None,
    allow_direct_egress: bool = False,
    session: aiohttp.ClientSession | None = None,
    codex_client: CodexClient | None = None,
) -> list[GrokModelInfo]:
    """Read the account-specific catalog through the resolved route or opted-in direct egress."""
    if not access_token or any(not 33 <= ord(char) <= 126 for char in access_token):
        raise GrokUpstreamError(INVALID_REQUEST_CODE, "Grok model catalog requires a valid access token")
    if route is None and not allow_direct_egress:
        raise GrokUpstreamError(GROK_TRANSPORT_ERROR_CODE, GROK_TRANSPORT_ERROR_MESSAGE)
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json", "Accept-Encoding": "identity"}
    timeout = aiohttp.ClientTimeout(total=_GROK_CATALOG_TIMEOUT_SECONDS)
    try:
        # Bound the entire exchange, including route fallback and body reads.
        async with asyncio.timeout(_GROK_CATALOG_TIMEOUT_SECONDS):
            if route is not None:
                owns_client = codex_client is None
                active_client = codex_client if codex_client is not None else CodexClient(create_codex_session())
                try:
                    resp = await active_client.request(
                        "GET",
                        _GROK_MODELS_URL,
                        route=route,
                        headers=headers,
                        timeout=timeout,
                        allow_redirects=False,
                        auto_decompress=False,
                        raise_for_status=False,
                        buffer_response=False,
                    )
                    try:
                        return await _read_grok_catalog(resp, access_token)
                    finally:
                        await release_codex_response(resp)
                finally:
                    if owns_client:
                        await active_client.close()
            async with lease_http_session(session) as client_session:
                async with client_session.get(
                    _GROK_MODELS_URL,
                    headers=headers,
                    timeout=timeout,
                    allow_redirects=False,
                    auto_decompress=False,
                    raise_for_status=False,
                ) as resp:
                    return await _read_grok_catalog(resp, access_token)
    except GrokUpstreamError:
        raise
    except Exception:
        # The transport (including response iteration and cleanup) can expose
        # upstream URLs, credentials or body text in exception messages.
        pass
    raise GrokUpstreamError(GROK_TRANSPORT_ERROR_CODE, GROK_TRANSPORT_ERROR_MESSAGE) from None


async def _read_grok_catalog(resp: Any, access_token: str) -> list[GrokModelInfo]:
    status = _response_status(resp)
    if not 200 <= status < 300:
        raise _grok_error_from_status(status, "")
    encoding = resp.headers.get("Content-Encoding", "identity").strip().lower()
    if encoding != "identity":
        raise GrokUpstreamError(INVALID_RESPONSE_CODE, _GROK_INVALID_CATALOG_MESSAGE, status)
    raw = bytearray()
    async for chunk in resp.content.iter_chunked(_GROK_CATALOG_CHUNK_SIZE):
        if len(raw) + len(chunk) > _GROK_CATALOG_MAX_BYTES:
            raise GrokUpstreamError(INVALID_RESPONSE_CODE, _GROK_INVALID_CATALOG_MESSAGE, status)
        raw.extend(chunk)
    try:
        document = json.loads(
            raw.decode("utf-8"), parse_constant=_reject_catalog_constant, object_pairs_hook=_unique_catalog_object
        )
        result = _parse_grok_catalog(document, access_token)
    except (ValueError, RecursionError):
        pass
    else:
        if not result:
            raise GrokUpstreamError(INVALID_RESPONSE_CODE, _GROK_EMPTY_CATALOG_MESSAGE, status)
        return result
    raise GrokUpstreamError(INVALID_RESPONSE_CODE, _GROK_INVALID_CATALOG_MESSAGE, status) from None


def _unique_catalog_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _reject_catalog_constant(_value: str) -> None:
    raise ValueError


def _parse_grok_catalog(document: Any, access_token: str) -> list[GrokModelInfo]:
    if isinstance(document, list):
        arrays = [document]
    elif isinstance(document, dict) and document.get("error") is None and not document.get("errors"):
        arrays = [document[key] for key in ("data", "models") if key in document]
    else:
        raise ValueError
    if not arrays or any(not isinstance(array, list) for array in arrays):
        raise ValueError
    if sum(len(array) for array in arrays) > _GROK_CATALOG_MAX_ROWS:
        raise ValueError
    models: dict[str, GrokModelInfo] = {}
    for array in arrays:
        for entry in array:
            if isinstance(entry, str):
                entry = {"id": entry}
            if not isinstance(entry, dict):
                raise ValueError
            info = _grok_model_info(entry)
            if info is not None:
                if access_token in info.model or access_token in info.display_name:
                    raise ValueError
                first = models.setdefault(info.model, info)
                if first.supports_parallel_tool_calls and not info.supports_parallel_tool_calls:
                    models[info.model] = replace(first, supports_parallel_tool_calls=False)
    return [models[key] for key in sorted(models)]


def _grok_model_info(entry: dict[str, Any]) -> GrokModelInfo | None:
    model = ""
    for key in ("model", "id"):
        value = entry.get(key)
        if value is not None and not isinstance(value, str):
            raise ValueError
        if isinstance(value, str) and value.strip() and not model:
            model = value.strip()
    if not _GROK_MODEL_SLUG.fullmatch(model) or ".." in model or _GROK_MEDIA_SLUG.search(model):
        return None
    # Legacy ID-only entries omit the backend; explicit non-Responses entries
    # and media outputs cannot be provisioned by this text Responses relay.
    if entry.get("api_backend") not in (None, "responses"):
        return None
    outputs = entry.get("output_modalities")
    if outputs is not None and (not isinstance(outputs, list) or outputs != ["text"]):
        return None
    display_name = model
    for key in ("name", "display_name"):
        value = entry.get(key)
        if isinstance(value, str) and value.isprintable() and 0 < len(value.strip()) <= _GROK_CATALOG_MAX_LABEL:
            display_name = value.strip()
            break
    efforts = entry.get("reasoning_efforts")
    reasoning_efforts: dict[str, None] = {}
    if isinstance(efforts, list):
        for item in efforts:
            value = (item.get("value") or item.get("id")) if isinstance(item, dict) else item
            if isinstance(value, str) and value.strip() in _GROK_REASONING_EFFORTS:
                reasoning_efforts[value.strip()] = None
    return GrokModelInfo(
        model=model,
        display_name=display_name,
        context_window=_catalog_token_limit(entry.get("context_window")),
        max_output_tokens=_catalog_token_limit(entry.get("max_completion_tokens")),
        reasoning_efforts=tuple(reasoning_efforts),
        supports_parallel_tool_calls=(
            entry.get("supports_parallel_tool_calls") is True
            and entry.get("supports_tools", True) is True
            and entry.get("supports_tool_use", True) is True
        ),
    )


def _catalog_token_limit(value: Any) -> int | None:
    return value if type(value) is int and 0 < value <= _GROK_CATALOG_MAX_TOKENS else None


async def stream_grok_response(
    payload: Mapping[str, JsonValue],
    *,
    access_token: str,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    idle_timeout_seconds: float | None = None,
    max_event_bytes: int | None = None,
    max_stream_bytes: int | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> AsyncGenerator[GrokStreamEvent, None]:
    """POST one Responses payload to the Grok CLI chat proxy and relay its SSE events.

    Yields every upstream JSON event in arrival order; usage stays on the
    terminal ``response.completed`` payload (:func:`grok_usage_from_event`).
    Bounded consumption failures surface as :class:`StreamIdleTimeoutError`
    and :class:`StreamEventTooLargeError`; a stream that ends without a
    terminal event raises :class:`GrokStreamError` with code
    ``stream_truncated`` instead of inventing one.

    Egress follows the repository policy: a resolved upstream route, or the
    shared pooled session only with ``allow_direct_egress=True``. A supplied
    ``codex_client`` stays owned by the caller; a constructed one is closed
    when the stream ends.
    """
    if not access_token:
        raise GrokUpstreamError(INVALID_REQUEST_CODE, GROK_TOKEN_REQUIRED_MESSAGE)
    body = strip_unsupported_grok_request_fields(payload)
    headers = build_grok_request_headers(access_token)
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="Grok response streaming",
    )
    url = f"{(base_url or GROK_CLI_CHAT_PROXY_BASE_URL).rstrip('/')}{GROK_RESPONSES_PATH}"
    idle_timeout = idle_timeout_seconds if idle_timeout_seconds is not None else GROK_STREAM_IDLE_TIMEOUT_SECONDS
    event_bytes = max_event_bytes if max_event_bytes is not None else GROK_MAX_EVENT_BYTES
    stream_bytes_cap = max_stream_bytes if max_stream_bytes is not None else GROK_MAX_STREAM_BYTES
    timeout = aiohttp.ClientTimeout(
        total=None,
        sock_connect=timeout_seconds if timeout_seconds is not None else GROK_CONNECT_TIMEOUT_SECONDS,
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
                    "Grok stream transport failure request_id=%s exception_type=%s",
                    get_request_id(),
                    type(exc).__name__,
                )
                raise GrokUpstreamError(GROK_TRANSPORT_ERROR_CODE, GROK_TRANSPORT_ERROR_MESSAGE) from None
            try:
                await _classify_response(resp)
                async for event in _iter_grok_sse_events(
                    resp,
                    idle_timeout_seconds=idle_timeout,
                    max_event_bytes=event_bytes,
                    max_stream_bytes=stream_bytes_cap,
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
                await _classify_response(resp)
                async for event in _iter_grok_sse_events(
                    resp,
                    idle_timeout_seconds=idle_timeout,
                    max_event_bytes=event_bytes,
                    max_stream_bytes=stream_bytes_cap,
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
            "Grok stream transport failure request_id=%s exception_type=%s",
            get_request_id(),
            type(exc).__name__,
        )
        # Unchained so no traceback logged further up prints transport text
        # that can embed the target URL or proxy credentials.
        raise GrokUpstreamError(GROK_TRANSPORT_ERROR_CODE, GROK_TRANSPORT_ERROR_MESSAGE) from None


async def _classify_response(resp: Any) -> None:
    """Reject anything that is not a 200 SSE response before relaying."""
    status = _response_status(resp)
    if status >= 400:
        body_text = await _read_bounded_text(resp, max_bytes=GROK_ERROR_BODY_MAX_BYTES)
        raise _grok_error_from_status(status, body_text)
    resp_headers = getattr(resp, "headers", None)
    content_type = ""
    if resp_headers is not None and hasattr(resp_headers, "get"):
        content_type = str(resp_headers.get("Content-Type", ""))
    if "text/event-stream" not in content_type.lower():
        logger.warning("Grok upstream returned a non-SSE response request_id=%s", get_request_id())
        await _read_bounded_text(resp, max_bytes=GROK_ERROR_BODY_MAX_BYTES)
        raise GrokUpstreamError(INVALID_RESPONSE_CODE, GROK_NON_SSE_MESSAGE, status)


def _grok_error_from_status(status: int, body_text: str) -> GrokUpstreamError:
    """Map one pre-stream HTTP rejection to its fixed credential-safe error."""
    if status == 401:
        return GrokUpstreamError("invalid_credentials", GROK_ERROR_MESSAGES["invalid_credentials"], status)
    if status == 403:
        return GrokUpstreamError("credential_forbidden", GROK_ERROR_MESSAGES["credential_forbidden"], status)
    if status == 402:
        return GrokUpstreamError("payment_required", GROK_ERROR_MESSAGES["payment_required"], status)
    if status == 426:
        return GrokUpstreamError("client_version_outdated", GROK_ERROR_MESSAGES["client_version_outdated"], status)
    if status == 429:
        if _is_free_usage_exhausted(body_text):
            return GrokUpstreamError("free_usage_exhausted", GROK_ERROR_MESSAGES["free_usage_exhausted"], status)
        return GrokUpstreamError("rate_limited", GROK_ERROR_MESSAGES["rate_limited"], status)
    return GrokUpstreamError(f"http_{status}" if status else INVALID_RESPONSE_CODE, GROK_GENERIC_ERROR_MESSAGE, status)


def _is_free_usage_exhausted(body_text: str) -> bool:
    lowered = body_text.lower()
    return any(marker in lowered for marker in GROK_FREE_USAGE_MARKERS)


async def _iter_grok_sse_events(
    resp: Any,
    *,
    idle_timeout_seconds: float,
    max_event_bytes: int,
    max_stream_bytes: int,
) -> AsyncIterator[GrokStreamEvent]:
    """Relay bounded SSE events from one open Grok response.

    Byte framing follows the SSE spec (CR / LF / CRLF line endings, blank-line
    separated events) with the same straddle-safe scanning the Codex relay
    uses. Comment-only and non-object data blocks are skipped. Terminal
    events are recognized from the ``event:`` header or the payload ``type``
    alone (see :func:`_is_grok_terminal_event`); the relay ends at the first
    terminal, so nothing after it is read.
    """
    saw_terminal = False
    try:
        buffer = bytearray()
        scanned = 0
        total_bytes = 0
        chunk_iterator = _chunk_iterator(resp)
        while True:
            next_chunk = asyncio.ensure_future(_next_chunk(chunk_iterator))
            try:
                chunk = await asyncio.wait_for(next_chunk, timeout=idle_timeout_seconds)
            except asyncio.TimeoutError:
                # wait_for already cancelled the read; the connection is done.
                raise StreamIdleTimeoutError() from None
            except StopAsyncIteration:
                break
            except asyncio.CancelledError:
                # A level-cancelled consumer scope re-cancels its host task on
                # every loop iteration; the deferring wait keeps that cascade
                # out of the chunk task (mirrors the Codex relay's helper).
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
                    if len(buffer) > max_event_bytes:
                        raise StreamEventTooLargeError(len(buffer), max_event_bytes)
                    break
                index, separator_len = separator
                event_end = index + separator_len
                raw_event = bytes(buffer[:event_end])
                del buffer[:event_end]
                scanned = 0
                if len(raw_event) > max_event_bytes:
                    raise StreamEventTooLargeError(len(raw_event), max_event_bytes)
                event = _event_from_block(raw_event)
                if event is None:
                    continue
                if _is_grok_terminal_event(event):
                    saw_terminal = True
                yield event
                if saw_terminal:
                    # The first terminal ends the relay: bytes after it are
                    # never read, so a chatty upstream cannot keep the
                    # connection and this generator alive past the answer.
                    return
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
            "Grok stream read failure request_id=%s exception_type=%s",
            get_request_id(),
            type(exc).__name__,
        )
        raise GrokStreamError(GROK_TRANSPORT_ERROR_CODE, GROK_TRANSPORT_ERROR_MESSAGE) from None
    if not saw_terminal:
        # The upstream closed (or the body ended) before a terminal event.
        # Report the truncation; never fabricate response.completed/failed.
        raise GrokStreamError(STREAM_TRUNCATED_CODE, GROK_STREAM_TRUNCATED_MESSAGE)


def _is_grok_terminal_event(event: GrokStreamEvent) -> bool:
    """Terminal by the SSE ``event:`` header or by the payload ``type`` alone.

    Some Responses events arrive without an ``event:`` header; the header is
    read first and the payload ``type`` is the fallback, including the typeless
    ``{"error": {...}}`` record, which is the ``error`` terminal on the public
    wrapper's reading too. Without the payload fallback a stream whose terminal
    is framed without the header would be misreported as truncated.
    """
    if event.event_type in GROK_TERMINAL_EVENT_TYPES:
        return True
    return _payload_terminal_type(event.payload) is not None


def _payload_terminal_type(payload: JsonObject) -> str | None:
    """Terminal type the payload declares on its own, else ``None``."""
    payload_type = payload.get("type")
    if isinstance(payload_type, str):
        return payload_type if payload_type in GROK_TERMINAL_EVENT_TYPES else None
    if isinstance(payload.get("error"), dict):
        return "error"
    return None


def _chunk_iterator(resp: Any) -> AsyncIterator[bytes]:
    """One chunk iterator per stream: ``iter_chunked`` restarts from zero on each call."""
    content = getattr(resp, "content", None)
    if content is not None and hasattr(content, "iter_chunked"):
        return content.iter_chunked(_SSE_READ_CHUNK_SIZE).__aiter__()
    raise GrokStreamError(GROK_TRANSPORT_ERROR_CODE, GROK_TRANSPORT_ERROR_MESSAGE)


async def _next_chunk(iterator: AsyncIterator[bytes]) -> bytes:
    return await iterator.__anext__()


def _event_from_block(raw_event: bytes) -> GrokStreamEvent | None:
    text = raw_event.decode("utf-8", errors="replace")
    payload = parse_sse_data_json(text)
    if payload is None:
        return None
    return GrokStreamEvent(event_type=extract_sse_event_type(text), payload=payload)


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
