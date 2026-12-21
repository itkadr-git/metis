"""Gemini subscription model-source adapter (Responses stream bridge).

Serving-side bridge between :mod:`app.core.clients.gemini_code_assist` (the
pinned Cloud Code ``v1internal`` Code Assist transport) and the OpenAI-compatible
model-source machinery. The eager-open helper here returns a stream that
satisfies the ``SourceResponsesStream`` / ``SourceDispatch`` contract: the
transport's wrapped ``{response, traceId}`` SSE frames are projected onto
canonical Responses SSE frames through
:class:`~app.modules.model_sources.gemini_responses.GeminiResponsesStreamProjector`,
the ``SourceStreamUsageParser`` maintains the shared
:class:`~app.modules.model_sources.forwarding.SourceUsageHolder`, and an
idempotent ``aclose()`` releases the upstream response even when the body was
never iterated -- so the public wrapper chain (normalization, keepalives,
failure synthesis, settlement) is reused unchanged.

Pipeline position: :func:`stream_generate_content` yields typed
:class:`~app.core.clients.gemini_code_assist.GeminiCodeAssistStreamEvent`
records lazily. This module (1) builds the official ``converter.ts`` request
envelope through :func:`~app.modules.model_sources.gemini_responses.build_code_assist_request`
-- the public ``gemini/<slug>`` id never reaches the wire, the upstream model
mapping and the operator-pinned ``base_url`` do -- (2) opens eagerly, so
pre-stream failures surface before an HTTP 200 exists to fail after, (3) feeds
every projected frame through the usage parser before it is yielded, so the
holder's observations are always at least as current as the bytes the consumer
received, and (4) adds the one bound the transport does not have: an overall
deadline on top of the transport's frame-idle and size bounds; the public path
never runs with an infinite total.

A truncation is never answered as complete: the projector raises at upstream
EOF when the stream carried no Code Assist response or closed without a
terminal result, and this module ends the body cleanly instead of synthesizing
a terminal -- the public wrapper produces the failure event and ``SourceDispatch``
settles the attempt as a released error. Cancellation and ``GeneratorExit`` are
never turned into upstream failures, and upstream error text and secrets are
never echoed: every mapped error carries a fixed, credential-safe message, and
a Google credential rejection is never surfaced to the client as 401/403 (that
is the client's own API-key status). Non-streaming requests use the native
``generateContent`` exchange through :func:`complete_gemini_response` -- one
wrapped response projected into one complete Responses object -- rather than
aggregating a stream.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Final

from app.core.clients.gemini_code_assist import (
    GEMINI_TRANSPORT_ERROR_MESSAGE,
    GeminiCodeAssistError,
    GeminiCodeAssistStreamEvent,
    generate_content,
    stream_generate_content,
)
from app.core.clients.stream_errors import StreamEventTooLargeError, StreamIdleTimeoutError
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.types import JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.json_guards import is_json_mapping
from app.core.utils.sse import extract_sse_event_type, parse_sse_data_json
from app.modules.model_sources.forwarding import (
    ModelSourceForwardingError,
    SourceResponsesCompletion,
    SourceResponsesStream,
    SourceStreamTransport,
    SourceStreamUsageParser,
    SourceUsageHolder,
    TimeoutPhase,
)
from app.modules.model_sources.gemini_responses import (
    GeminiResponsesStreamProjector,
    build_code_assist_request,
    project_code_assist_completion,
)

# Overall bound for one adapted stream (open plus every projected event),
# aligned with the Cursor and Grok adapters' source total budget.
GEMINI_SOURCE_TOTAL_DEADLINE_SECONDS: Final[float] = 600.0
# The non-streaming native exchange gets the same overall budget: a long
# generation is bounded by this connect-to-body timeout instead of the
# transport's short default.
GEMINI_SOURCE_COMPLETION_TIMEOUT_SECONDS: Final[float] = 600.0
# The transport classified the HTTP head before the first frame: the adapted
# stream's honest upstream status.
GEMINI_SOURCE_UPSTREAM_STATUS_CODE: Final[int] = 200

# Fixed client-facing mappings for Code Assist rejections, keyed by the
# transport's classified ``GeminiCodeAssistError.code``: ``(status, error
# code, message)``. Upstream error bodies and frame payloads are never echoed,
# so every message is fixed here. Credential rejections are recoded to 502
# (never 401/403, which an API-key client would read as its own key being
# rejected); quota exhaustion and rate limits surface as 429; the upstream
# HTTP status survives only on ``upstream_status_code`` (the request-log row),
# never as the client status.
_GEMINI_TRANSPORT_ERROR_MAPPINGS: Final[Mapping[str, tuple[int, str, str]]] = {
    "invalid_credentials": (
        502,
        "model_source_credentials_error",
        "The Gemini subscription credentials were rejected by the Google Code Assist upstream",
    ),
    "credential_forbidden": (
        502,
        "model_source_credentials_error",
        "The Gemini subscription credentials are not allowed for this request",
    ),
    "quota_exhausted": (429, "gemini_quota_exhausted", "The Gemini account quota is exhausted"),
    "rate_limited": (429, "gemini_rate_limited", "The Gemini upstream rate limit was hit"),
    "transport_error": (502, "model_source_unreachable", GEMINI_TRANSPORT_ERROR_MESSAGE),
    "invalid_response": (
        502,
        "invalid_upstream_response",
        "Gemini Code Assist upstream sent a response this source cannot decode",
    ),
    "deadline_exceeded": (
        504,
        "model_source_timeout",
        "Gemini Code Assist stream exceeded the total deadline",
    ),
    "operation_timeout": (
        502,
        "gemini_onboarding_timeout",
        "Gemini Code Assist onboarding did not complete within the polling deadline",
    ),
    "operation_failed": (
        502,
        "gemini_onboarding_failed",
        "Gemini Code Assist onboarding operation ended with an error",
    ),
}
_GENERIC_GEMINI_UPSTREAM_MAPPING: Final[tuple[int, str, str]] = (
    502,
    "gemini_upstream_error",
    "Gemini upstream request failed",
)


@dataclass(slots=True)
class GeminiStreamOutcome:
    """The serving-visible terminal outcome of one adapted stream (health input).

    ``terminal`` stays ``None`` until the stream projected a terminal frame:
    ``"completed"`` for a genuine success terminal, the projector's incomplete
    reason (``"content_filter"`` / ``"max_output_tokens"``) for an incomplete
    one. Truncation, cancellation and mid-stream failures leave ``None`` --
    those verdicts come from the stream's own error and cancel paths.
    """

    terminal: str | None = None


def _error_code(payload: Mapping[str, JsonValue]) -> str | None:
    error = payload.get("error")
    if not isinstance(error, Mapping):
        return None
    code = error.get("code")
    return code if isinstance(code, str) else None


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
        payload={"error": {"message": message, "type": "upstream_error", "code": code}},
        upstream_status_code=upstream_status_code,
        timeout_phase=timeout_phase,
    )


def gemini_transport_rejection_error(exc: GeminiCodeAssistError) -> ModelSourceForwardingError:
    """Map one Code Assist failure to its fixed, credential-safe forwarding error.

    The classified code selects the fixed table row; unknown codes fall back
    to the generic 502. Unchained: no traceback further up can print transport
    text that can embed the target URL or proxy credentials.
    """
    status_code, code, message = _GEMINI_TRANSPORT_ERROR_MAPPINGS.get(exc.code, _GENERIC_GEMINI_UPSTREAM_MAPPING)
    timeout_phase: TimeoutPhase | None = "total" if exc.code == "deadline_exceeded" else None
    return _forwarding_error(
        status_code, code, message, upstream_status_code=exc.status_code, timeout_phase=timeout_phase
    )


def _total_deadline_error(total_seconds: float) -> ModelSourceForwardingError:
    return _forwarding_error(
        504,
        "model_source_timeout",
        f"Gemini source stream exceeded its {total_seconds:.0f}s overall deadline",
        timeout_phase="total",
    )


def _first_event_timeout_error() -> ModelSourceForwardingError:
    """The upstream accepted the request but went silent before the first frame."""
    return _forwarding_error(
        504,
        "model_source_timeout",
        "Gemini upstream did not send the first SSE frame",
        timeout_phase="first_frame",
    )


def _idle_timeout_error(idle_seconds: float) -> ModelSourceForwardingError:
    return _forwarding_error(
        504,
        "model_source_idle_timeout",
        f"Gemini source stream went idle for {idle_seconds:.0f}s",
        timeout_phase="idle",
    )


def _size_error(limit_bytes: int) -> ModelSourceForwardingError:
    return _forwarding_error(
        502,
        "invalid_upstream_response",
        f"Gemini upstream SSE stream exceeded the {limit_bytes}-byte bound",
        upstream_status_code=GEMINI_SOURCE_UPSTREAM_STATUS_CODE,
    )


def _empty_stream_error() -> ModelSourceForwardingError:
    """A ``200`` SSE response that closed before its first frame fails the open."""
    return _forwarding_error(
        502,
        "invalid_upstream_response",
        "Gemini upstream closed the stream before the first SSE frame",
        upstream_status_code=GEMINI_SOURCE_UPSTREAM_STATUS_CODE,
    )


async def _next_gemini_event(
    events: AsyncGenerator[GeminiCodeAssistStreamEvent, None],
    *,
    deadline_at: float,
    total_seconds: float,
    scheduler: Scheduler,
    clock: Clock,
) -> GeminiCodeAssistStreamEvent | None:
    """One transport frame, ``None`` at upstream EOF, under the overall deadline.

    The deadline is the only bound this adapter adds: it expires the wait even
    when the upstream keeps trickling frames (each frame resets the transport's
    own idle window forever). Expiry is a ``model_source_timeout`` 504 with
    phase ``total`` -- never an idle verdict, which is the transport's own
    bound.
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


def _record_stream_outcome(outcome: "GeminiStreamOutcome | None", frames: list[bytes]) -> None:
    """Decode the stream's own terminal frame into the serving-visible outcome.

    The terminal frame is the last one :meth:`GeminiResponsesStreamProjector.finish`
    built; decoding it (once, here) keeps the health verdict keyed on the
    projector's single source of truth instead of re-parsing relayed chunks in
    the settlement layer. A frame that carries no recognizable terminal leaves
    the outcome untouched.
    """
    if outcome is None or not frames:
        return
    block = frames[-1].decode("utf-8", errors="replace")
    event_type = extract_sse_event_type(block)
    if event_type == "response.completed":
        outcome.terminal = "completed"
        return
    if event_type != "response.incomplete":
        return
    payload = parse_sse_data_json(block)
    response = payload.get("response") if isinstance(payload, Mapping) else None
    details = response.get("incomplete_details") if is_json_mapping(response) else None
    reason = details.get("reason") if is_json_mapping(details) else None
    outcome.terminal = reason if isinstance(reason, str) and reason else "incomplete"


def _terminal_frames(projector: GeminiResponsesStreamProjector, outcome: "GeminiStreamOutcome | None") -> list[bytes]:
    """The terminal frames at upstream EOF, or a clean truncation end.

    ``finish`` raises exactly the truncation verdicts -- the upstream closed
    before any Code Assist response, or carried content without a terminal
    result. Like the Cursor adapter, this module ends the body cleanly instead
    of raising: the public wrapper synthesizes the client-visible failure and
    the dispatch settles the attempt as a released error. A truncated stream is
    never answered as a complete success.
    """
    try:
        frames = [frame.encode("utf-8") for frame in projector.finish()]
    except ModelSourceForwardingError as exc:
        if _error_code(exc.payload) == "invalid_upstream_response":
            return []
        raise
    _record_stream_outcome(outcome, frames)
    return frames


async def _gemini_source_body(
    events: AsyncGenerator[GeminiCodeAssistStreamEvent, None],
    pending_frames: list[bytes],
    projector: GeminiResponsesStreamProjector,
    outcome: GeminiStreamOutcome | None,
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

    The open's ``pending_frames`` carry the frames projected from the events it
    already pulled (the ``response.created`` frame first); every further event
    is projected and fed through the usage parser before it is yielded, so the
    holder's observations (response id, created envelope, terminal kind, delta
    chars, usage) are always at least as current as the bytes the consumer
    received. At upstream EOF the projector's terminal frames close the body;
    a truncation verdict ends it cleanly without a terminal. Cancellation and
    ``GeneratorExit`` propagate as-is; the transport latch in ``finally`` still
    runs.
    """
    eof = False
    try:
        while True:
            if not pending_frames:
                if eof:
                    break
                event = await _next_gemini_event(
                    events,
                    deadline_at=deadline_at,
                    total_seconds=total_seconds,
                    scheduler=scheduler,
                    clock=clock,
                )
                if event is None:
                    eof = True
                    pending_frames = _terminal_frames(projector, outcome)
                else:
                    pending_frames = [frame.encode("utf-8") for frame in projector.feed(event.payload)]
                if not pending_frames:
                    continue
            frame = pending_frames.pop(0)
            usage_parser.feed(frame)
            yield frame
        usage_parser.finish()
    except GeminiCodeAssistError as exc:
        raise gemini_transport_rejection_error(exc) from None
    except StreamIdleTimeoutError:
        raise _idle_timeout_error(idle_seconds) from None
    except StreamEventTooLargeError as exc:
        raise _size_error(exc.limit_bytes) from None
    except (asyncio.CancelledError, GeneratorExit):
        raise
    finally:
        # The latch closes the transport exactly once even when two callers
        # close concurrently, and awaiting it defers the caller's cancellation
        # until the release completed.
        await transport.aclose()


async def open_gemini_responses_stream(
    payload: Mapping[str, JsonValue],
    *,
    access_token: str,
    model: str,
    public_model: str,
    project: str | None = None,
    session_id: str | None = None,
    route: ResolvedUpstreamRoute | None = None,
    allow_direct_egress: bool = False,
    base_url: str | None = None,
    idle_timeout_seconds: float | None = None,
    total_deadline_seconds: float | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
    outcome: GeminiStreamOutcome | None = None,
) -> SourceResponsesStream:
    """Open one Gemini Responses stream eagerly: the first frames arrive before this returns.

    Every pre-stream failure -- the capability refusal (:func:`build_code_assist_request`
    re-runs the request translation, so a direct caller cannot skip it),
    egress-guard, transport loss, an upstream rejection, a stream closed before
    its first frame, an idle or overall-deadline expiry -- surfaces here as a
    :class:`ModelSourceForwardingError`, before any HTTP 200 exists for a
    caller to fail after. On success the returned stream's ``body`` first
    yields the projected frames of the events the open already pulled (the
    ``response.created`` frame first), ``usage_holder.first_frame_at`` is
    stamped (the source proved it is producing) and ``aclose()`` is idempotent,
    closing the upstream response even when the body was never iterated.

    ``model`` is the upstream Cloud Code model id from the source's
    ``upstream_model`` mapping and ``public_model`` is the public
    ``gemini/<slug>`` id the client addressed -- the envelope carries the
    upstream mapping, every projected response object reports the public id.
    ``project`` is the account's resolved Cloud Code project (setup-owned).
    ``total_deadline_seconds`` bounds the whole stream (open plus every
    projected event); ``None`` takes :data:`GEMINI_SOURCE_TOTAL_DEADLINE_SECONDS`,
    so the public path never runs without an overall bound. ``idle_timeout_seconds``
    passes through to the transport unchanged. ``base_url`` is an optional
    versioned Code Assist base override; the pinned source route leaves it
    ``None`` so the transport retains the official ``/v1internal`` path.
    Egress follows the repository-wide policy: a resolved upstream
    route, or direct egress only with the opt-in.
    """
    total_seconds = (
        total_deadline_seconds if total_deadline_seconds is not None else GEMINI_SOURCE_TOTAL_DEADLINE_SECONDS
    )
    deadline_at = clock.monotonic() + total_seconds
    # One stateless turn per dispatch: fresh per-request prompt and session
    # identifiers, minted here and never reused or surfaced (the envelope is
    # the only consumer).
    user_prompt_id = uuid.uuid4().hex
    wire_session_id = session_id if session_id is not None else uuid.uuid4().hex
    # The translation re-runs the capability refusal so a direct caller cannot
    # skip it; unsupported input fails before the transport exists.
    envelope = build_code_assist_request(
        payload,
        model=model,
        user_prompt_id=user_prompt_id,
        project=project,
        session_id=wire_session_id,
    )
    events = stream_generate_content(
        envelope,
        access_token=access_token,
        base_url=base_url,
        idle_timeout_seconds=idle_timeout_seconds,
        route=route,
        allow_direct_egress=allow_direct_egress,
        scheduler=scheduler,
        clock=clock,
    )
    stack = AsyncExitStack()
    projector = GeminiResponsesStreamProjector(public_model=public_model)
    try:
        # The transport owns the route session / pooled session and the upstream
        # response; closing the async generator runs its cleanup, and a
        # never-iterated body reaches the same latch through
        # ``SourceResponsesStream.aclose()``.
        stack.push_async_callback(events.aclose)
        first_frames: list[bytes] = []
        while not first_frames:
            event = await _next_gemini_event(
                events,
                deadline_at=deadline_at,
                total_seconds=total_seconds,
                scheduler=scheduler,
                clock=clock,
            )
            if event is None:
                raise _empty_stream_error()
            first_frames = [frame.encode("utf-8") for frame in projector.feed(event.payload)]
    except GeminiCodeAssistError as exc:
        await _transport_stack_close(stack, scheduler=scheduler)
        raise gemini_transport_rejection_error(exc) from None
    except StreamIdleTimeoutError:
        await _transport_stack_close(stack, scheduler=scheduler)
        raise _first_event_timeout_error() from None
    except StreamEventTooLargeError as exc:
        await _transport_stack_close(stack, scheduler=scheduler)
        raise _size_error(exc.limit_bytes) from None
    except BaseException:
        # Includes the mapped total-deadline error and cancellation: a client
        # that leaves during the open still releases the transport exactly once.
        await _transport_stack_close(stack, scheduler=scheduler)
        raise

    usage_holder = SourceUsageHolder()
    # The open returns with the first frames in hand: the instant the source
    # proved it is producing (mirrors ``forwarding.stream_responses``).
    usage_holder.first_frame_at = clock.monotonic()
    usage_parser = SourceStreamUsageParser(usage_holder, response_shape="responses")
    transport = SourceStreamTransport(stack, scheduler=scheduler)
    body = _gemini_source_body(
        events,
        first_frames,
        projector,
        outcome,
        usage_parser,
        transport,
        idle_seconds=idle_timeout_seconds if idle_timeout_seconds is not None else 300.0,
        deadline_at=deadline_at,
        total_seconds=total_seconds,
        scheduler=scheduler,
        clock=clock,
    )
    return SourceResponsesStream(
        body=body,
        usage_holder=usage_holder,
        upstream_status_code=GEMINI_SOURCE_UPSTREAM_STATUS_CODE,
        transport=transport,
    )


async def complete_gemini_response(
    payload: Mapping[str, JsonValue],
    *,
    access_token: str,
    model: str,
    public_model: str,
    project: str | None = None,
    session_id: str | None = None,
    route: ResolvedUpstreamRoute | None = None,
    allow_direct_egress: bool = False,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
) -> SourceResponsesCompletion:
    """Serve one non-streaming Responses completion through native ``generateContent``.

    The same envelope discipline as the streaming opener (upstream model on
    the wire, public model on the projection, the capability refusal re-run),
    one buffered exchange, and the wrapped response projected into one
    complete Responses object via
    :func:`~app.modules.model_sources.gemini_responses.project_code_assist_completion`.
    A rejected or undecodable upstream response surfaces as its fixed mapped
    :class:`ModelSourceForwardingError`; the exchange is bounded by
    ``timeout_seconds`` (``None`` takes
    :data:`GEMINI_SOURCE_COMPLETION_TIMEOUT_SECONDS`).
    """
    envelope = build_code_assist_request(
        payload,
        model=model,
        user_prompt_id=uuid.uuid4().hex,
        project=project,
        session_id=session_id if session_id is not None else uuid.uuid4().hex,
    )
    try:
        response = await generate_content(
            envelope,
            access_token=access_token,
            base_url=base_url,
            timeout_seconds=(
                timeout_seconds if timeout_seconds is not None else GEMINI_SOURCE_COMPLETION_TIMEOUT_SECONDS
            ),
            route=route,
            allow_direct_egress=allow_direct_egress,
        )
    except GeminiCodeAssistError as exc:
        raise gemini_transport_rejection_error(exc) from None
    return project_code_assist_completion(
        response.payload,
        public_model=public_model,
        upstream_status_code=GEMINI_SOURCE_UPSTREAM_STATUS_CODE,
    )


async def _transport_stack_close(stack: AsyncExitStack, *, scheduler: Scheduler) -> None:
    from app.core.utils.shared_future import _await_cleanup_deferring_cancellation

    await _await_cleanup_deferring_cancellation(stack.aclose(), scheduler=scheduler)


__all__ = [
    "GEMINI_SOURCE_COMPLETION_TIMEOUT_SECONDS",
    "GeminiStreamOutcome",
    "GEMINI_SOURCE_TOTAL_DEADLINE_SECONDS",
    "GEMINI_SOURCE_UPSTREAM_STATUS_CODE",
    "complete_gemini_response",
    "gemini_transport_rejection_error",
    "open_gemini_responses_stream",
]
