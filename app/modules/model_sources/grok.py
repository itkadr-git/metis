"""One Grok subscription stream for JSON and SSE Responses.

Open eagerly to surface errors before HTTP 200 and bound the whole relay in
addition to the client's per-event, connect and idle limits. Each chunk is
one UTF-8 SSE frame. Public dispatches map the model name and reconstruct
missing terminal output without retaining the delta stream. The usage parser
observes provider counts even when the public failure frame is redacted.

An interrupted relay ends without a terminal: the SSE wrapper synthesizes a
failure or the JSON collector rejects the partial result. SourceDispatch
releases the reservation and the idempotent transport closes even when the
body was never iterated. Credential rejections never surface as client 401/403.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Mapping
from contextlib import AsyncExitStack
from typing import Final

import aiohttp

from app.core.clients.codex import CodexClient
from app.core.clients.grok import (
    GROK_MAX_EVENT_BYTES,
    GROK_STREAM_IDLE_TIMEOUT_SECONDS,
    GROK_TRANSPORT_ERROR_CODE,
    GROK_TRANSPORT_ERROR_MESSAGE,
    STREAM_TRUNCATED_CODE,
    GrokClientError,
    GrokStreamEvent,
    stream_grok_response,
)
from app.core.clients.grok import GrokModelInfo as GrokModelInfo
from app.core.clients.grok import list_grok_models as list_grok_models
from app.core.clients.stream_errors import StreamEventTooLargeError, StreamIdleTimeoutError
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.openai.parsing import classify_event_type
from app.core.types import JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.json_guards import is_json_mapping
from app.core.utils.shared_future import _await_cleanup_deferring_cancellation
from app.core.utils.sse import (
    format_sse_event,
    format_sse_event_from_text,
    parse_sse_data_json,
    sse_event_type_from_block,
)
from app.modules.model_sources.forwarding import (
    ERROR_MODEL_SOURCE_RESPONSE_FAILED,
    ERROR_MODEL_SOURCE_RESPONSE_INVALID,
    ModelSourceForwardingError,
    SourceResponsesStream,
    SourceStreamTransport,
    SourceStreamUsageParser,
    SourceTerminalFailure,
    SourceUsageHolder,
    TimeoutPhase,
)
from app.modules.model_sources.grok_ownership import GrokStateTurn
from app.modules.model_sources.grok_policy import GROK_CACHE_FIELDS
from app.modules.model_sources.grok_tools import grok_event_invokes_tool

# Overall bound for one adapted stream (open plus every relayed event). The
# relay itself is unbounded in total by design (liveness is its idle gap);
# this adapter adds the finite budget the model-source public path expects,
# aligned with the source total budget (`forwarding._DEFAULT_SOURCE_TIMEOUT_SECONDS`).
GROK_SOURCE_TOTAL_DEADLINE_SECONDS: Final[float] = 600.0
# The relay's SSE classification verified an HTTP 200 ``text/event-stream``
# response before the first event: the adapted stream's honest upstream status.
GROK_SOURCE_UPSTREAM_STATUS_CODE: Final[int] = 200

# Fixed client-facing message for the header/type agreement violation. The
# conflicting values are never quoted: the frame is upstream-controlled data.
GROK_SOURCE_PROTOCOL_FAILURE_MESSAGE: Final[str] = (
    "Grok upstream sent an SSE event header that contradicts the event JSON type"
)

# Fixed client-facing mappings for pre-stream Grok rejections, keyed by the
# relay's classified ``GrokUpstreamError`` code: ``(status, error code,
# message)``. Bodies are never echoed, so every message is fixed here.
# Credential rejections are recoded to 502 (never 401/403, which an API-key
# client would read as its own key being rejected); quota exhaustion and rate
# limits surface as 429; the upstream HTTP status survives only on
# ``upstream_status_code`` (the request-log row), never as the client status.
_GROK_UPSTREAM_ERROR_MAPPINGS: Final[Mapping[str, tuple[int, str, str]]] = {
    "invalid_credentials": (
        502,
        "model_source_credentials_error",
        "The Grok subscription credentials were rejected by the Grok upstream",
    ),
    "credential_forbidden": (
        502,
        "model_source_credentials_error",
        "The Grok subscription credentials are not allowed for this request",
    ),
    "payment_required": (
        502,
        "grok_payment_required",
        "Grok credits are exhausted; a Grok subscription or credits are required",
    ),
    "client_version_outdated": (
        502,
        "grok_client_version_outdated",
        "The pinned Grok CLI client version was rejected as outdated",
    ),
    "free_usage_exhausted": (
        429,
        "grok_free_usage_exhausted",
        "The Grok account free usage is exhausted",
    ),
    "rate_limited": (
        429,
        "grok_rate_limited",
        "The Grok upstream rate limit was hit",
    ),
    "invalid_response": (
        502,
        "invalid_upstream_response",
        "Grok upstream returned a non-SSE response",
    ),
}
_GENERIC_GROK_UPSTREAM_MAPPING: Final[tuple[int, str, str]] = (
    502,
    "grok_upstream_error",
    "Grok upstream request failed",
)


_TERMINAL_CODES: Final[Mapping[str, str]] = {
    "invalid_credentials": "invalid_credentials",
    "credential_forbidden": "credential_forbidden",
    "payment_required": "payment_required",
    "free_usage_exhausted": "free_usage_exhausted",
    "rate_limit_exceeded": "rate_limited",
    "rate_limited": "rate_limited",
    "server_error": "server_error",
}
_TERMINAL_STATUSES: Final[Mapping[int, str]] = {
    401: "invalid_credentials",
    402: "payment_required",
    403: "credential_forbidden",
    429: "rate_limited",
}


def _terminal_failure(payload: Mapping[str, JsonValue], kind: str) -> SourceTerminalFailure | None:
    """Use only the error detail selected by the event shape, never provider prose."""
    if kind == "response.failed":
        response = payload.get("response")
        detail = response.get("error") if is_json_mapping(response) else None
    else:
        detail = payload.get("error", payload)
    if not is_json_mapping(detail):
        return None
    code = detail.get("code")
    if "code" in detail:
        reason = _TERMINAL_CODES.get(code) if isinstance(code, str) else None
    else:
        status = detail.get("status_code", detail.get("status"))
        if type(status) is not int:
            return None
        reason = "server_error" if 500 <= status < 600 else _TERMINAL_STATUSES.get(status)
    if reason is None:
        return None
    return SourceTerminalFailure(*_GROK_UPSTREAM_ERROR_MAPPINGS.get(reason, _GENERIC_GROK_UPSTREAM_MAPPING))


def _error_envelope(message: str, code: str) -> dict[str, JsonValue]:
    return {"error": {"message": message, "type": "upstream_error", "code": code}}


def _forwarding_error(
    status_code: int,
    code: str,
    message: str,
    *,
    upstream_status_code: int | None = None,
    timeout_phase: TimeoutPhase | None = None,
) -> ModelSourceForwardingError:
    return ModelSourceForwardingError(
        status_code=status_code,
        payload=_error_envelope(message, code),
        upstream_status_code=upstream_status_code,
        timeout_phase=timeout_phase,
    )


def _grok_rejection_error(exc: GrokClientError) -> ModelSourceForwardingError:
    """Map one Grok relay failure to its fixed, credential-safe forwarding error.

    Transport failures keep the relay's own fixed message (unchained so no
    traceback upstream prints transport text that can embed URLs or proxy
    credentials); classified rejections map through the fixed table; unknown
    codes fall back to the generic 502. The upstream HTTP status is preserved
    on ``upstream_status_code`` only.
    """
    if exc.code == GROK_TRANSPORT_ERROR_CODE:
        return _forwarding_error(502, "model_source_unreachable", GROK_TRANSPORT_ERROR_MESSAGE)
    status_code, code, message = _GROK_UPSTREAM_ERROR_MAPPINGS.get(exc.code, _GENERIC_GROK_UPSTREAM_MAPPING)
    return _forwarding_error(status_code, code, message, upstream_status_code=exc.status_code)


def _total_deadline_error(total_seconds: float) -> ModelSourceForwardingError:
    return _forwarding_error(
        504,
        "model_source_timeout",
        f"Grok source stream exceeded its {total_seconds:.0f}s overall deadline",
        timeout_phase="total",
    )


def _first_event_timeout_error() -> ModelSourceForwardingError:
    """The upstream accepted the request but went silent before the first event."""
    return _forwarding_error(
        504,
        "model_source_timeout",
        "Grok upstream did not send the first SSE event",
        timeout_phase="first_frame",
    )


def _idle_timeout_error(idle_seconds: float) -> ModelSourceForwardingError:
    return _forwarding_error(
        504,
        "model_source_idle_timeout",
        f"Grok source stream went idle for {idle_seconds:.0f}s",
        timeout_phase="idle",
    )


def _size_error(limit_bytes: int) -> ModelSourceForwardingError:
    return _forwarding_error(
        502,
        "invalid_upstream_response",
        f"Grok upstream SSE stream exceeded the {limit_bytes}-byte bound",
        upstream_status_code=GROK_SOURCE_UPSTREAM_STATUS_CODE,
    )


def _empty_stream_error() -> ModelSourceForwardingError:
    """A ``200`` SSE response that closed before its first event fails the open."""
    return _forwarding_error(
        502,
        "invalid_upstream_response",
        "Grok upstream closed the stream before the first SSE event",
        upstream_status_code=GROK_SOURCE_UPSTREAM_STATUS_CODE,
    )


def _canonical_payload(event: GrokStreamEvent) -> Mapping[str, JsonValue]:
    """Resolve one relayed event's type before projecting the public response.

    The SSE ``event:`` header and the JSON ``type`` must agree: a missing
    (absent or null) JSON type is filled from a valid header so the relayed
    frame carries the type on both the ``event:`` line and inside the JSON,
    and two different non-empty types are a protocol failure -- a frame the
    public contract cannot classify consistently must fail closed, not pick a
    side. A non-string ``type`` is neither absent nor a conflicting string:
    it stays untouched and the frame carries the JSON alone.
    """
    header_type = event.event_type
    payload = event.payload
    payload_type = payload.get("type")
    if isinstance(payload_type, str) and payload_type:
        if header_type and header_type != payload_type:
            raise _forwarding_error(502, "invalid_upstream_response", GROK_SOURCE_PROTOCOL_FAILURE_MESSAGE)
        return payload
    if header_type and payload_type is None:
        return {**payload, "type": header_type}
    return payload


class GrokFunctionStream:
    """Complete sparse function lifecycles on one client stream, after SSE normalization."""

    def __init__(self) -> None:
        self._opened: dict[str, int] = {}
        self._closed: set[str] = set()
        self._by_index: dict[int, tuple[str, str | None]] = {}
        self._by_item_id: dict[str, int] = {}
        self._contiguous_args: set[int] = set()
        self._next_sequence = 0

    def project(self, block: str) -> Iterator[str]:
        kind = sse_event_type_from_block(block)
        if not kind or not kind.startswith("response."):
            yield block
            return
        payload = parse_sse_data_json(block)
        if payload is None:
            yield block
            return
        if kind in ("response.function_call_arguments.delta", "response.function_call_arguments.done"):
            bound = self._bind_arguments(payload)
            if bound is not None:
                yield self._number(bound, block if bound is payload else None)
            return
        if kind in ("response.output_item.added", "response.output_item.done"):
            index, item = payload.get("output_index"), payload.get("item")
            if type(index) is int and index >= 0 and is_json_mapping(item) and item.get("type") == "function_call":
                call_id = item.get("call_id")
                if not isinstance(call_id, str) or not call_id.strip() or call_id in self._closed:
                    return
                if kind == "response.output_item.added":
                    if not self._open(index, item, call_id):
                        return
                elif _complete_function_item(item):
                    yield from self._complete(index, item, call_id, done=payload)
                    return
        elif kind == "response.completed" and is_json_mapping(response := payload.get("response")):
            output = response.get("output")
            if response.get("status") == "completed" and response.get("error") is None and isinstance(output, list):
                for index, item in enumerate(output):
                    if not is_json_mapping(item) or not _complete_function_item(item):
                        continue
                    call_id = item.get("call_id")
                    if isinstance(call_id, str) and call_id.strip() and call_id not in self._closed:
                        yield from self._complete(index, item, call_id)
        yield self._number(payload, block)

    def _open(self, index: int, item: Mapping[str, JsonValue], call_id: str) -> bool:
        item_id = item.get("id")
        if call_id in self._opened or index in self._by_index:
            return False
        if item_id is not None:
            if not isinstance(item_id, str) or not item_id.strip() or item_id in self._by_item_id:
                return False
            self._by_item_id[item_id] = index
        self._opened[call_id] = index
        self._by_index[index] = (call_id, item_id)
        self._contiguous_args.add(index)
        return True

    def _bind_arguments(self, event: dict[str, JsonValue]) -> dict[str, JsonValue] | None:
        index, item_id = event.get("output_index"), event.get("item_id")
        item_index = self._by_item_id.get(item_id) if isinstance(item_id, str) else None
        if index is None:
            index = item_index
        binding = self._by_index.get(index) if type(index) is int else None
        if (
            binding is None
            or (item_id is not None and item_id != binding[1])
            or event.get("call_id", binding[0]) != binding[0]
        ):
            # After a gap, appending a later delta corrupts the client's JSON prefix.
            # Wait for full arguments on arguments.done or the completed item.
            if binding is None and item_index is None:
                self._contiguous_args.clear()
            if type(index) is int:
                self._contiguous_args.discard(index)
            if item_index is not None:
                self._contiguous_args.discard(item_index)
            return None
        call_id, expected_id = binding
        if call_id in self._closed:
            return None
        index = self._opened[call_id]
        if event["type"] == "response.function_call_arguments.delta":
            if index not in self._contiguous_args:
                return None
        else:
            self._contiguous_args.discard(index)
        if event.get("output_index") == index and item_id == expected_id:
            return event
        bound = {**event, "output_index": index}
        if expected_id is not None:
            bound["item_id"] = expected_id
        return bound

    def _complete(
        self, index: int, item: Mapping[str, JsonValue], call_id: str, *, done: dict[str, JsonValue] | None = None
    ) -> Iterator[str]:
        if call_id not in self._opened:
            if not self._open(index, item, call_id):
                return
            yield self._number({"type": "response.output_item.added", "output_index": index, "item": item})
        elif self._by_index.get(index) != (call_id, item.get("id")):
            return
        self._closed.add(call_id)
        yield self._number(done or {"type": "response.output_item.done", "output_index": index, "item": item})

    def _number(self, event: dict[str, JsonValue], original: str | None = None) -> str:
        sequence = event.get("sequence_number")
        if type(sequence) is int and sequence >= self._next_sequence:
            self._next_sequence = sequence + 1
            return original if original is not None else format_sse_event(event)
        block = format_sse_event({**event, "sequence_number": self._next_sequence})
        self._next_sequence += 1
        return block


def _complete_function_item(item: Mapping[str, JsonValue]) -> bool:
    name = item.get("name")
    return (
        item.get("type") == "function_call"
        and item.get("status", "completed") == "completed"
        and isinstance(name, str)
        and bool(name.strip())
        and isinstance(item.get("arguments"), str)
    )


class _GrokResponseFrames:
    """One public response projection for SSE and JSON; never retain the delta stream."""

    def __init__(self, public_model: str | None, state_turn: GrokStateTurn | None, *, tools_disabled: bool) -> None:
        self.public_model = public_model
        self._state_turn = state_turn
        self._tools_disabled = tools_disabled
        self.tool_violation = False
        self.terminal_failure: SourceTerminalFailure | None = None
        self._items: dict[int, tuple[int, JsonValue]] = {}
        self._retained_bytes = 0

    def encode(self, event: GrokStreamEvent) -> tuple[bytes, Mapping[str, JsonValue]]:
        observed = payload = _canonical_payload(event)
        if self.public_model is None:
            return format_sse_event(payload).encode("utf-8"), observed
        kind = classify_event_type(payload)
        if self._tools_disabled and grok_event_invokes_tool(payload):
            self.tool_violation = True
            kind = "response.failed"
            observed = {**payload, "type": kind}
        if kind in ("response.failed", "error"):
            # Provider error messages and nested diagnostics may reflect credentials.
            if not self.tool_violation:
                self.terminal_failure = _terminal_failure(payload, kind)
            if self.terminal_failure is None:
                error = _error_envelope(
                    "Grok upstream failed to produce a response", ERROR_MODEL_SOURCE_RESPONSE_FAILED
                )
            else:
                error = _error_envelope(self.terminal_failure.message, self.terminal_failure.code)
            failure: dict[str, JsonValue] = {"type": kind}
            if kind == "response.failed":
                failure["response"] = {"object": "response", "status": "failed", "model": self.public_model, **error}
            else:
                failure.update(error)
            if type(sequence := payload.get("sequence_number")) is int:
                failure["sequence_number"] = sequence
            payload = failure
        elif is_json_mapping(response := payload.get("response")):
            public = {**response, "model": self.public_model}
            for field in GROK_CACHE_FIELDS:
                public.pop(field, None)
            if kind in ("response.completed", "response.incomplete"):
                if public.get("output") in (None, []) and self._items:
                    public["output"] = [self._items[index][1] for index in sorted(self._items)]
                if public.get("usage") is None and is_json_mapping(usage := payload.get("usage")):
                    public["usage"] = usage
            payload = {**payload, "response": public}
        if not GROK_CACHE_FIELDS.isdisjoint(payload):
            payload = {key: value for key, value in payload.items() if key not in GROK_CACHE_FIELDS}
        if "model" in payload:
            payload = {**payload, "model": self.public_model}
        # Validate UTF-8 and finite numbers before the dispatch can charge a JSON client.
        try:
            text = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            frame = format_sse_event_from_text(payload, text).encode("utf-8")
        except (ValueError, RecursionError):
            raise _forwarding_error(
                502,
                ERROR_MODEL_SOURCE_RESPONSE_INVALID,
                "Grok upstream returned an invalid JSON event",
                upstream_status_code=GROK_SOURCE_UPSTREAM_STATUS_CODE,
            ) from None
        if len(frame) > GROK_MAX_EVENT_BYTES:
            raise _size_error(GROK_MAX_EVENT_BYTES)
        if kind in ("response.output_item.added", "response.output_item.done"):
            index, item = payload.get("output_index"), payload.get("item")
            if type(index) is int and index >= 0 and is_json_mapping(item):
                previous = self._items.get(index)
                self._retained_bytes += len(frame) - (previous[0] if previous is not None else 0)
                if self._retained_bytes > GROK_MAX_EVENT_BYTES:
                    raise _forwarding_error(
                        502,
                        ERROR_MODEL_SOURCE_RESPONSE_INVALID,
                        "Grok output items exceeded the response size limit",
                        upstream_status_code=GROK_SOURCE_UPSTREAM_STATUS_CODE,
                    )
                self._items[index] = (len(frame), item)
        if self._state_turn is not None:
            self._state_turn.observe(payload)
        return frame, observed if kind in ("response.failed", "error") else payload


async def _next_grok_event(
    events: AsyncGenerator[GrokStreamEvent, None],
    *,
    deadline_at: float,
    total_seconds: float,
    scheduler: Scheduler,
    clock: Clock,
) -> GrokStreamEvent | None:
    """One relayed event, ``None`` at upstream EOF, under the overall deadline.

    The deadline is the only bound this adapter adds: it expires the wait even
    when the upstream keeps trickling bytes (each byte resets the relay's own
    idle window forever). Expiry is a ``model_source_timeout`` 504 with phase
    ``total`` -- never an idle verdict, which is the relay's own bound.
    """
    remaining = deadline_at - clock.monotonic()
    if remaining <= 0:
        raise _total_deadline_error(total_seconds)
    try:
        return await scheduler.wait_for(events.__anext__(), remaining)
    except StopAsyncIteration:
        return None
    except TimeoutError:
        raise _total_deadline_error(total_seconds) from None


async def _grok_source_body(
    events: AsyncGenerator[GrokStreamEvent, None],
    first_frame: tuple[bytes, Mapping[str, JsonValue]],
    frames: _GrokResponseFrames,
    usage_holder: SourceUsageHolder,
    transport: SourceStreamTransport,
    *,
    idle_seconds: float,
    deadline_at: float,
    total_seconds: float,
    scheduler: Scheduler,
    clock: Clock,
) -> AsyncIterator[bytes]:
    """Relay canonical full-frame SSE bytes; release the transport exactly once.

    The first frame is the one the open built from the event it already
    pulled; every further frame is built from one relayed event, fed through
    the usage parser before it is yielded so the holder's observations
    (response id, created envelope, terminal kind, delta chars, usage) are
    always at least as current as the bytes the consumer received. A
    truncation after the relay started ends the body cleanly -- without a
    terminal and without an error -- so the SSE wrapper or JSON collector
    reports failure and the dispatch releases the reservation.
    Cancellation and ``GeneratorExit`` propagate as-is; the
    transport latch in ``finally`` still runs.
    """
    usage_parser = SourceStreamUsageParser(usage_holder, response_shape="responses")
    frame_bytes, observed = first_frame
    try:
        while True:
            usage_parser.feed_responses_event(observed)
            usage_holder.terminal_failure = frames.terminal_failure
            yield frame_bytes
            if frames.tool_violation or usage_holder.terminal_failure is not None:
                return
            next_event = await _next_grok_event(
                events,
                deadline_at=deadline_at,
                total_seconds=total_seconds,
                scheduler=scheduler,
                clock=clock,
            )
            if next_event is None:
                break
            frame_bytes, observed = frames.encode(next_event)
    except GrokClientError as exc:
        if exc.code == STREAM_TRUNCATED_CODE:
            return
        raise _grok_rejection_error(exc) from None
    except StreamIdleTimeoutError:
        raise _idle_timeout_error(idle_seconds) from None
    except StreamEventTooLargeError as exc:
        raise _size_error(exc.limit_bytes) from None
    except (asyncio.CancelledError, GeneratorExit):
        raise
    finally:
        # A plain ``async with`` unwinds unshielded; the latch closes the relay
        # exactly once even when two callers close concurrently, and awaiting
        # it defers the caller's cancellation until the release completed.
        await transport.aclose()


async def open_grok_responses_stream(
    payload: Mapping[str, JsonValue],
    *,
    access_token: str,
    public_model: str | None = None,
    state_turn: GrokStateTurn | None = None,
    route: ResolvedUpstreamRoute | None = None,
    session: aiohttp.ClientSession | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
    idle_timeout_seconds: float | None = None,
    max_event_bytes: int | None = None,
    max_stream_bytes: int | None = None,
    total_deadline_seconds: float | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> SourceResponsesStream:
    """Open one Grok Responses stream eagerly: the first event arrives before this returns.

    Every pre-stream failure -- the egress guard, transport loss, an HTTP
    rejection, a non-SSE 200, a stream closed before its first event, an
    overall-deadline expiry -- surfaces here as a
    :class:`ModelSourceForwardingError`, before any HTTP 200 exists for a
    caller to fail after, so a route can answer with a proper error response
    instead of a broken stream. On success the returned stream's ``body``
    first yields the already-relayed first event's frame,
    ``usage_holder.first_frame_at`` is stamped (the source proved it is
    producing) and ``aclose()`` is idempotent, closing the relay even when the
    body was never iterated.

    ``total_deadline_seconds`` bounds the whole stream (open plus every
    relayed event) on top of the relay's connect, first-event/idle and size
    bounds; ``None`` takes :data:`GROK_SOURCE_TOTAL_DEADLINE_SECONDS`, so the
    public path never runs without an overall bound. The remaining bounds pass
    through to :func:`stream_grok_response` unchanged. Egress follows the
    relay's policy: a resolved upstream route, or the shared pooled session
    only with the direct-egress opt-in.
    """
    total_seconds = total_deadline_seconds if total_deadline_seconds is not None else GROK_SOURCE_TOTAL_DEADLINE_SECONDS
    deadline_at = clock.monotonic() + total_seconds
    events = stream_grok_response(
        payload,
        access_token=access_token,
        idle_timeout_seconds=idle_timeout_seconds,
        max_event_bytes=max_event_bytes,
        max_stream_bytes=max_stream_bytes,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
    )
    stack = AsyncExitStack()
    try:
        # The relay owns the session lease / codex client; closing the async
        # generator runs its cleanup, and a never-iterated body reaches the
        # same latch through ``SourceResponsesStream.aclose()``.
        stack.push_async_callback(events.aclose)
        first_event = await _next_grok_event(
            events,
            deadline_at=deadline_at,
            total_seconds=total_seconds,
            scheduler=scheduler,
            clock=clock,
        )
    except GrokClientError as exc:
        await _await_cleanup_deferring_cancellation(stack.aclose(), scheduler=scheduler)
        if exc.code == STREAM_TRUNCATED_CODE:
            # The upstream returned SSE 200 and closed before any event.
            raise _empty_stream_error() from None
        raise _grok_rejection_error(exc) from None
    except StreamIdleTimeoutError:
        await _await_cleanup_deferring_cancellation(stack.aclose(), scheduler=scheduler)
        raise _first_event_timeout_error() from None
    except StreamEventTooLargeError as exc:
        await _await_cleanup_deferring_cancellation(stack.aclose(), scheduler=scheduler)
        raise _size_error(exc.limit_bytes) from None
    except BaseException:
        # Includes the mapped total-deadline error and cancellation: a client
        # that leaves during the open still releases the relay exactly once.
        await _await_cleanup_deferring_cancellation(stack.aclose(), scheduler=scheduler)
        raise

    if first_event is None:
        # The relay reports an event-less close as a truncation, so a clean
        # EOF before any event has no first frame to relay: fail the open
        # with the empty-stream verdict instead of returning a frameless body.
        await _await_cleanup_deferring_cancellation(stack.aclose(), scheduler=scheduler)
        raise _empty_stream_error()
    try:
        # Build (and thus validate: header/type agreement) the first frame
        # here, so a first-event protocol failure is a pre-200 error too.
        frames = _GrokResponseFrames(public_model, state_turn, tools_disabled=payload.get("tool_choice") == "none")
        first_frame = frames.encode(first_event)
    except BaseException:
        await _await_cleanup_deferring_cancellation(stack.aclose(), scheduler=scheduler)
        raise

    usage_holder = SourceUsageHolder()
    # The open returns with the first event in hand: the instant the source
    # proved it is producing (mirrors ``forwarding.stream_responses``).
    usage_holder.first_frame_at = clock.monotonic()
    transport = SourceStreamTransport(stack, scheduler=scheduler)
    body = _grok_source_body(
        events,
        first_frame,
        frames,
        usage_holder,
        transport,
        idle_seconds=idle_timeout_seconds if idle_timeout_seconds is not None else GROK_STREAM_IDLE_TIMEOUT_SECONDS,
        deadline_at=deadline_at,
        total_seconds=total_seconds,
        scheduler=scheduler,
        clock=clock,
    )
    return SourceResponsesStream(
        body=body,
        usage_holder=usage_holder,
        upstream_status_code=GROK_SOURCE_UPSTREAM_STATUS_CODE,
        transport=transport,
    )
