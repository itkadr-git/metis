"""Grok subscription model-source adapter (unactivated increment).

Serving-side bridge between :mod:`app.core.clients.grok` (the typed Grok CLI
chat-proxy SSE relay) and the OpenAI-compatible model-source machinery: the
eager-open helper here returns a stream that satisfies the
``SourceResponsesStream`` / ``SourceDispatch`` contract -- ``body`` yielding
canonical full-frame SSE bytes, a ``SourceUsageHolder`` maintained by the
existing ``SourceStreamUsageParser``, and an idempotent ``aclose()`` that
releases the relay even when the body was never iterated -- so a future Grok
subscription model source can reuse the existing public wrapper chain
(normalization, keepalives, failure synthesis, settlement) unchanged.

Nothing is wired yet: routing, selection, the public API, the dashboard and
any production caller are later changes. This module is inert until something
constructs it.

Pipeline position: :func:`stream_grok_response` yields typed
:class:`GrokStreamEvent` records lazily. This module (1) opens eagerly, so
pre-stream failures surface before an HTTP 200 exists to fail after, (2)
reframes every event through :func:`format_sse_event`, reconciling the SSE
``event:`` header with the JSON ``type`` -- a missing type is filled from a
valid header, a contradiction is a protocol failure -- so each relayed chunk
is exactly one complete UTF-8 frame, and (3) adds the one bound the relay
does not have: an overall deadline on top of the client's connect,
first-event/idle and size bounds; the public path never runs with an infinite
total. A truncation after the relay started ends the body cleanly without a
terminal -- the public wrapper synthesizes the failure event and
``SourceDispatch`` releases the reservation. Cancellation and
``GeneratorExit`` are never turned into upstream failures, and upstream
bodies and secrets are never echoed: every mapped error carries a fixed,
credential-safe message, and a Grok credential rejection is never surfaced to
the client as 401/403 (that is the client's own API-key status).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import AsyncExitStack
from typing import Final

import aiohttp

from app.core.clients.codex import CodexClient
from app.core.clients.grok import (
    GROK_STREAM_IDLE_TIMEOUT_SECONDS,
    GROK_TRANSPORT_ERROR_CODE,
    GROK_TRANSPORT_ERROR_MESSAGE,
    STREAM_TRUNCATED_CODE,
    GrokClientError,
    GrokStreamEvent,
    stream_grok_response,
)
from app.core.clients.stream_errors import StreamEventTooLargeError, StreamIdleTimeoutError
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.types import JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.shared_future import _await_cleanup_deferring_cancellation
from app.core.utils.sse import format_sse_event
from app.modules.model_sources.forwarding import (
    ModelSourceForwardingError,
    SourceResponsesStream,
    SourceStreamTransport,
    SourceStreamUsageParser,
    SourceUsageHolder,
    TimeoutPhase,
)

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


def _canonical_frame(event: GrokStreamEvent) -> str:
    """Reframe one relayed event as the canonical single-event SSE block.

    The SSE ``event:`` header and the JSON ``type`` must agree: a missing
    (absent or null) JSON type is filled from a valid header so the relayed
    frame carries the type on both the ``event:`` line and inside the JSON,
    and two different non-empty types are a protocol failure -- a frame the
    public contract cannot classify consistently must fail closed, not pick a
    side. A non-string ``type`` is neither absent nor a conflicting string:
    it stays untouched and the frame carries the JSON alone, exactly as the
    upstream wrote it. ``format_sse_event`` emits ``event: <type>\\ndata:
    {json}\\n\\n`` with LF-only framing and ASCII-safe JSON, so every yielded
    chunk is one complete, UTF-8-encodable frame the public wrapper relays
    without reassembly ambiguity.
    """
    header_type = event.event_type
    payload = event.payload
    payload_type = payload.get("type")
    if isinstance(payload_type, str) and payload_type:
        if header_type and header_type != payload_type:
            raise _forwarding_error(502, "invalid_upstream_response", GROK_SOURCE_PROTOCOL_FAILURE_MESSAGE)
        return format_sse_event(payload)
    if header_type and payload_type is None:
        framed = dict(payload)
        framed["type"] = header_type
        return format_sse_event(framed)
    return format_sse_event(payload)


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
    first_frame_bytes: bytes,
    usage_parser: SourceStreamUsageParser,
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
    terminal and without an error -- so the public wrapper synthesizes the
    client-visible failure event and the dispatch settles the attempt as a
    released error. Cancellation and ``GeneratorExit`` propagate as-is; the
    transport latch in ``finally`` still runs.
    """
    frame_bytes = first_frame_bytes
    try:
        while True:
            usage_parser.feed(frame_bytes)
            yield frame_bytes
            next_event = await _next_grok_event(
                events,
                deadline_at=deadline_at,
                total_seconds=total_seconds,
                scheduler=scheduler,
                clock=clock,
            )
            if next_event is None:
                break
            frame_bytes = _canonical_frame(next_event).encode("utf-8")
        usage_parser.finish()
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
        first_frame_bytes = _canonical_frame(first_event).encode("utf-8")
    except BaseException:
        await _await_cleanup_deferring_cancellation(stack.aclose(), scheduler=scheduler)
        raise

    usage_holder = SourceUsageHolder()
    # The open returns with the first event in hand: the instant the source
    # proved it is producing (mirrors ``forwarding.stream_responses``).
    usage_holder.first_frame_at = clock.monotonic()
    usage_parser = SourceStreamUsageParser(usage_holder, response_shape="responses")
    transport = SourceStreamTransport(stack, scheduler=scheduler)
    body = _grok_source_body(
        events,
        first_frame_bytes,
        usage_parser,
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
