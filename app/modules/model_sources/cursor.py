"""Cursor subscription model-source adapter (Responses projection).

Serving-side bridge between :mod:`app.core.clients.cursor_agent` (the
one-turn text Agent v1 Run over HTTP/2 Connect) and the OpenAI-compatible
model-source machinery. The eager-open helper here returns a stream that
satisfies the ``SourceResponsesStream`` / ``SourceDispatch`` contract: the
Agent v1 event stream is projected onto canonical Responses SSE frames --
one synthetic ``response.created`` bookkeeping frame, one
``response.output_text.delta`` frame per text delta, and one
``response.completed`` terminal carrying the transport's ``TurnEnded`` usage
-- so the existing public wrapper chain (normalization, keepalives, failure
synthesis, settlement) is reused unchanged.

Transport capability boundary, enforced before any account is acquired:
this increment serves exactly one plain-text turn. A payload carrying tools,
a tool choice, a system prompt, a remote conversation reference or
structured (history) input is refused with a typed
:class:`ModelSourceForwardingError` (:func:`cursor_source_payload_refusal`)
-- never silently degraded -- and the refusal is checked again inside the
serving opener so no account is spent on a doomed dispatch.

Pipeline position: :func:`stream_agent_run` yields typed ``CursorAgentEvent``
records lazily. This module (1) opens eagerly, so pre-stream failures
surface before an HTTP 200 exists to fail after, (2) projects every event
onto canonical full-frame SSE bytes, and (3) adds the one bound the
transport does not have: an overall deadline on top of the transport's own
response-head, frame-idle and size bounds; the public path never runs with
an infinite total. A truncation after the stream started
(``stream_truncated``) ends the body cleanly without a terminal -- the
public wrapper synthesizes the failure event and ``SourceDispatch`` settles
the attempt as released. Cancellation and ``GeneratorExit`` are never turned
into upstream failures, and upstream error text and secrets are never
echoed: every mapped error carries a fixed, credential-safe message, and a
Cursor credential rejection is never surfaced to the client as 401/403
(that is the client's own API-key status).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import AsyncExitStack
from typing import Final

from app.core.clients.cursor_agent import (
    CURSOR_AGENT_IDLE_TIMEOUT_CODE,
    CURSOR_AGENT_STREAM_TRUNCATED_CODE,
    CURSOR_AGENT_TRANSPORT_ERROR_MESSAGE,
    CursorAgentError,
    CursorAgentEvent,
    CursorAgentUsage,
    stream_agent_run,
)
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.types import JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.sse import format_sse_event
from app.modules.model_sources.forwarding import (
    ModelSourceForwardingError,
    SourceResponsesStream,
    SourceStreamTransport,
    SourceStreamUsageParser,
    SourceUsageHolder,
    TimeoutPhase,
)

# Overall bound for one adapted stream (open plus every projected event),
# aligned with the source total budget the Grok adapter uses
# (``forwarding._DEFAULT_SOURCE_TIMEOUT_SECONDS``).
CURSOR_SOURCE_TOTAL_DEADLINE_SECONDS: Final[float] = 600.0
# The transport verified an HTTP/2 200 response head before streaming: the
# adapted stream's honest upstream status.
CURSOR_SOURCE_UPSTREAM_STATUS_CODE: Final[int] = 200
# The ``X-Cursor-Client-Version`` the reference client pins -- the CLI build
# the reviewed protocol schema was captured from (proto/agent.proto header).
CURSOR_AGENT_CLIENT_VERSION: Final[str] = "2026.08.25-3e8eec8"

# Fixed client-facing mappings for pre-stream and mid-stream Cursor
# rejections, keyed by the transport's own failure code: ``(status, error
# code, message)``. Trailer text and frame payloads are never echoed, so
# every message is fixed here. Credential rejections are recoded to 502
# (never 401/403, which an API-key client would read as its own key being
# rejected); upstream rate limits surface as 429; the upstream HTTP status
# survives only on ``upstream_status_code`` (the request-log row), never as
# the client status.
_CURSOR_TRANSPORT_ERROR_MAPPINGS: Final[Mapping[str, tuple[int, str, str]]] = {
    "transport_error": (
        502,
        "model_source_unreachable",
        CURSOR_AGENT_TRANSPORT_ERROR_MESSAGE,
    ),
    "capability_unavailable": (
        502,
        "model_source_unreachable",
        "Cursor streaming requires the native HTTP/2 egress helper; install codex-lb-native-egress",
    ),
    "unauthenticated": (
        502,
        "model_source_credentials_error",
        "The Cursor subscription credentials were rejected by the Cursor upstream",
    ),
    "permission_denied": (
        502,
        "model_source_credentials_error",
        "The Cursor subscription credentials are not allowed for this request",
    ),
    "resource_exhausted": (
        429,
        "cursor_rate_limited",
        "The Cursor subscription upstream rate limit was hit",
    ),
    "unsupported_exec": (
        502,
        "cursor_interaction_unsupported",
        "Cursor upstream requested an interactive capability this source does not support",
    ),
    "invalid_response": (
        502,
        "invalid_upstream_response",
        "Cursor upstream sent a response the source cannot decode",
    ),
    "stream_limit_exceeded": (
        502,
        "invalid_upstream_response",
        "Cursor upstream stream exceeded the total response size bound",
    ),
    "idle_timeout": (
        504,
        "model_source_idle_timeout",
        "Cursor upstream stream stalled beyond the frame idle timeout",
    ),
    "stream_truncated": (
        502,
        "invalid_upstream_response",
        "Cursor upstream closed the stream without a terminal",
    ),
}
_GENERIC_CURSOR_UPSTREAM_MAPPING: Final[tuple[int, str, str]] = (
    502,
    "cursor_upstream_error",
    "Cursor upstream request failed",
)

_ERROR_TYPE_UPSTREAM: Final[str] = "upstream_error"
_ERROR_TYPE_REQUEST: Final[str] = "invalid_request_error"


def _error_envelope(message: str, code: str, *, error_type: str) -> dict[str, JsonValue]:
    return {"error": {"message": message, "type": error_type, "code": code}}


def _forwarding_error(
    status_code: int,
    code: str,
    message: str,
    *,
    error_type: str = _ERROR_TYPE_UPSTREAM,
    upstream_status_code: int | None = None,
    timeout_phase: TimeoutPhase | None = None,
) -> ModelSourceForwardingError:
    return ModelSourceForwardingError(
        status_code=status_code,
        payload=_error_envelope(message, code, error_type=error_type),
        upstream_status_code=upstream_status_code,
        timeout_phase=timeout_phase,
    )


def cursor_transport_rejection_error(exc: CursorAgentError) -> ModelSourceForwardingError:
    """Map one transport failure to its fixed, credential-safe forwarding error.

    HTTP-status codes (``http_<status>``) map by class: 401/403 are credential
    rejections, 429 an upstream rate limit, everything else the generic
    upstream failure with the status preserved on ``upstream_status_code``.
    """
    mapping = _CURSOR_TRANSPORT_ERROR_MAPPINGS.get(exc.code)
    upstream_status = exc.status_code
    if upstream_status is None and exc.code.startswith("http_"):
        try:
            upstream_status = int(exc.code.removeprefix("http_"))
        except ValueError:
            upstream_status = None
    if mapping is None:
        if exc.code.startswith("http_"):
            if upstream_status in (401, 403):
                mapping = _CURSOR_TRANSPORT_ERROR_MAPPINGS["unauthenticated"]
            elif upstream_status == 429:
                mapping = _CURSOR_TRANSPORT_ERROR_MAPPINGS["resource_exhausted"]
            else:
                mapping = (502, "cursor_upstream_error", "Cursor upstream request failed with an HTTP error")
        else:
            mapping = _GENERIC_CURSOR_UPSTREAM_MAPPING
    status_code, code, message = mapping
    timeout_phase: TimeoutPhase | None = "idle" if exc.code == CURSOR_AGENT_IDLE_TIMEOUT_CODE else None
    return _forwarding_error(
        status_code,
        code,
        message,
        upstream_status_code=upstream_status,
        timeout_phase=timeout_phase,
    )


_SINGLE_TURN_HISTORY_MESSAGE: Final[str] = (
    "The Cursor subscription source serves a single plain-text turn: send 'input' as one string "
    "without conversation history or tool outputs"
)


def _single_turn_input_text(payload: Mapping[str, JsonValue]) -> str | None:
    """The one user text of the request, or ``None`` when the shape is not one.

    Both served shapes carry exactly one plain text turn: the raw string the
    client sent, and the route's normalized form of that string -- one user
    message item with one ``input_text`` content part (the shape
    ``Requests._normalize_input_text`` produces). Anything else -- several
    turns, assistant/tool roles, multiple or non-text content parts -- is
    history this transport has no wire representation for.
    """
    input_value = payload.get("input")
    if isinstance(input_value, str):
        return input_value
    if not isinstance(input_value, list) or len(input_value) != 1 or not isinstance(input_value[0], dict):
        return None
    item = input_value[0]
    if item.get("role") != "user":
        return None
    content = item.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict):
        return None
    part = content[0]
    part_text = part.get("text")
    if part.get("type") != "input_text" or not isinstance(part_text, str):
        return None
    return part_text


def cursor_source_payload_refusal(payload: Mapping[str, JsonValue]) -> ModelSourceForwardingError | None:
    """The typed refusal for a payload this one-turn text transport cannot serve.

    The transport serves exactly one plain-text user turn: ``input`` must be
    that turn -- the raw string or the route's normalized single-user-message
    form of it -- and ``tools`` / ``tool_choice`` / ``instructions`` /
    ``conversation`` must be absent or empty. Structured multi-turn or
    tool-bearing input is history this transport has no wire representation
    for, so it is refused -- never silently flattened. ``None`` means the
    payload is within the served slice.
    """
    input_value = _single_turn_input_text(payload)
    if input_value is None:
        return _forwarding_error(
            400,
            "model_source_history_unsupported",
            _SINGLE_TURN_HISTORY_MESSAGE,
            error_type=_ERROR_TYPE_REQUEST,
        )
    if not input_value.strip():
        return _forwarding_error(
            400,
            "model_source_invalid_request",
            "The Cursor subscription source requires non-empty 'input' text",
            error_type=_ERROR_TYPE_REQUEST,
        )
    if payload.get("tools") or payload.get("tool_choice") is not None:
        return _forwarding_error(
            400,
            "model_source_tools_unsupported",
            "The Cursor subscription source does not support tool calls; remove 'tools' and 'tool_choice'",
            error_type=_ERROR_TYPE_REQUEST,
        )
    instructions = payload.get("instructions")
    if isinstance(instructions, str) and instructions.strip():
        return _forwarding_error(
            400,
            "model_source_system_prompt_unsupported",
            "The Cursor subscription source does not support a system prompt; remove 'instructions'",
            error_type=_ERROR_TYPE_REQUEST,
        )
    if payload.get("conversation") is not None:
        return _forwarding_error(
            400,
            "model_source_continuity_unsupported",
            "The Cursor subscription source is served statelessly: remote conversation references are not supported",
            error_type=_ERROR_TYPE_REQUEST,
        )
    return None


def _total_deadline_error(total_seconds: float) -> ModelSourceForwardingError:
    return _forwarding_error(
        504,
        "model_source_timeout",
        f"Cursor source stream exceeded its {total_seconds:.0f}s overall deadline",
        timeout_phase="total",
    )


def _empty_stream_error() -> ModelSourceForwardingError:
    """The stream closed before producing any event fails the open."""
    return _forwarding_error(
        502,
        "invalid_upstream_response",
        "Cursor upstream closed the stream before the first event",
        upstream_status_code=CURSOR_SOURCE_UPSTREAM_STATUS_CODE,
    )


def _usage_mapping(usage: CursorAgentUsage | None) -> dict[str, JsonValue]:
    """The Responses usage object of one completed response, counts as decoded.

    Absent ``TurnEndedUpdate`` token fields project as zero-nested values the
    Responses schema requires; nothing beyond what the transport decoded is
    invented. The parser fails closed on invalid counts, so honest zeros keep
    limited-key settlement working without fabricating upstream totals.
    """
    input_tokens = usage.input_tokens if usage is not None and usage.input_tokens is not None else 0
    output_tokens = usage.output_tokens if usage is not None and usage.output_tokens is not None else 0
    cached_tokens = usage.cache_read_tokens if usage is not None and usage.cache_read_tokens is not None else 0
    reasoning_tokens = usage.reasoning_tokens if usage is not None and usage.reasoning_tokens is not None else 0
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "input_tokens_details": {"cached_tokens": cached_tokens},
        "output_tokens_details": {"reasoning_tokens": reasoning_tokens},
        "total_tokens": input_tokens + output_tokens,
    }


class _CursorResponseIds:
    """The synthetic Responses identifiers of one adapted run.

    The Agent v1 protocol carries no Responses ids, so the adapter mints
    locally unique ones: they identify this projection to the client and the
    request log, and are never sent upstream.
    """

    __slots__ = ("created_at", "message_id", "response_id")

    def __init__(self, *, created_at: int) -> None:
        self.response_id = f"resp_{uuid.uuid4().hex}"
        self.message_id = f"msg_{uuid.uuid4().hex}"
        self.created_at = created_at


def _created_frame(ids: _CursorResponseIds, model: str) -> str:
    response: dict[str, JsonValue] = {
        "id": ids.response_id,
        "object": "response",
        "created_at": ids.created_at,
        "status": "in_progress",
        "model": model,
        "output": [],
    }
    return format_sse_event({"type": "response.created", "response": response})


def _delta_frame(text: str) -> str:
    frame: dict[str, JsonValue] = {"type": "response.output_text.delta", "delta": text}
    return format_sse_event(frame)


def _completed_frame(ids: _CursorResponseIds, model: str, text: str, usage: CursorAgentUsage | None) -> str:
    message_item: dict[str, JsonValue] = {
        "type": "message",
        "id": ids.message_id,
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    }
    response: dict[str, JsonValue] = {
        "id": ids.response_id,
        "object": "response",
        "created_at": ids.created_at,
        "status": "completed",
        "model": model,
        "output": [message_item],
        "output_text": text,
        "usage": _usage_mapping(usage),
    }
    frame: dict[str, JsonValue] = {"type": "response.completed", "response": response}
    return format_sse_event(frame)


async def _next_cursor_event(
    events: AsyncGenerator[CursorAgentEvent, None],
    *,
    deadline_at: float,
    total_seconds: float,
    scheduler: Scheduler,
    clock: Clock,
) -> CursorAgentEvent | None:
    """One transport event, ``None`` at upstream EOF, under the overall deadline.

    The deadline is the only bound this adapter adds: it expires the wait even
    when the upstream keeps trickling frames (each frame resets the
    transport's own idle window forever). Expiry is a ``model_source_timeout``
    504 with phase ``total`` -- never an idle verdict, which is the
    transport's own bound.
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


async def _cursor_source_body(
    events: AsyncGenerator[CursorAgentEvent, None],
    created_frame_bytes: bytes,
    first_frame_bytes: bytes,
    ids: _CursorResponseIds,
    model: str,
    usage_parser: SourceStreamUsageParser,
    transport: SourceStreamTransport,
    *,
    first_event_text: str | None,
    deadline_at: float,
    total_seconds: float,
    scheduler: Scheduler,
    clock: Clock,
) -> AsyncIterator[bytes]:
    """Relay canonical full-frame SSE bytes; release the transport exactly once.

    The ``response.created`` frame and the first projected event frame are the
    bytes the open built; every further event is projected onto its frame and
    fed through the usage parser before it is yielded, so the holder's
    observations (response id, created envelope, terminal kind, delta chars,
    usage) are always at least as current as the bytes the consumer received.
    A truncation after the stream started (``stream_truncated``) ends the body
    cleanly -- without a terminal and without an error -- so the public
    wrapper synthesizes the client-visible failure event and the dispatch
    settles the attempt as a released error. Cancellation and
    ``GeneratorExit`` propagate as-is; the transport latch in ``finally``
    still runs.
    """
    # The open's first event frame already carries its text/terminal; the
    # accumulated output text starts from that delta so the completed frame
    # reports the whole answer, not just the deltas after the first.
    text_parts: list[str] = [first_event_text] if first_event_text else []
    frame_bytes = created_frame_bytes
    first = True
    try:
        while True:
            usage_parser.feed(frame_bytes)
            yield frame_bytes
            if first:
                frame_bytes = first_frame_bytes
                first = False
                continue
            event = await _next_cursor_event(
                events,
                deadline_at=deadline_at,
                total_seconds=total_seconds,
                scheduler=scheduler,
                clock=clock,
            )
            if event is None:
                break
            if event.kind == "text":
                text = event.text or ""
                text_parts.append(text)
                frame_bytes = _delta_frame(text).encode("utf-8")
                continue
            # The terminal event: project the run's full text and usage, then
            # stop -- the transport ends its stream right after the terminal.
            frame_bytes = _completed_frame(ids, model, "".join(text_parts), event.usage).encode("utf-8")
            usage_parser.feed(frame_bytes)
            yield frame_bytes
            break
        usage_parser.finish()
    except CursorAgentError as exc:
        if exc.code == CURSOR_AGENT_STREAM_TRUNCATED_CODE:
            return
        raise cursor_transport_rejection_error(exc) from None
    except (asyncio.CancelledError, GeneratorExit):
        raise
    finally:
        # The latch closes the transport exactly once even when two callers
        # close concurrently, and awaiting it defers the caller's cancellation
        # until the release completed.
        await transport.aclose()


async def open_cursor_responses_stream(
    payload: Mapping[str, JsonValue],
    *,
    access_token: str,
    model: str,
    route: ResolvedUpstreamRoute | None = None,
    allow_direct_egress: bool = False,
    base_url: str | None = None,
    idle_timeout_seconds: float | None = None,
    total_deadline_seconds: float | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> SourceResponsesStream:
    """Open one Cursor Responses stream eagerly: the first event arrives before this returns.

    Every pre-stream failure -- the capability refusal (:func:`cursor_source_payload_refusal`,
    re-checked here so a direct caller cannot skip it), the native-egress
    capability error, transport loss, an upstream rejection, an idle or
    overall-deadline expiry -- surfaces here as a
    :class:`ModelSourceForwardingError`, before any HTTP 200 exists for a
    caller to fail after. On success the returned stream's ``body`` first
    yields the synthetic ``response.created`` frame, then the frame of the
    event the open already pulled, ``usage_holder.first_frame_at`` is stamped
    (the source proved it is producing) and ``aclose()`` is idempotent,
    closing the transport even when the body was never iterated.

    ``model`` is the upstream Cursor model id from the source's
    ``upstream_model`` mapping -- the public ``cursor/<slug>`` id never
    reaches the wire payload. ``total_deadline_seconds`` bounds the whole
    stream (open plus every projected event); ``None`` takes
    :data:`CURSOR_SOURCE_TOTAL_DEADLINE_SECONDS`, so the public path never
    runs without an overall bound. ``idle_timeout_seconds`` passes through to
    the transport unchanged, and ``base_url`` overrides the pinned Cursor API
    host when the source row stores one. Egress follows the repository-wide
    policy: a resolved upstream route, or direct native egress only with the
    opt-in.
    """
    refusal = cursor_source_payload_refusal(payload)
    if refusal is not None:
        raise refusal
    total_seconds = (
        total_deadline_seconds if total_deadline_seconds is not None else CURSOR_SOURCE_TOTAL_DEADLINE_SECONDS
    )
    deadline_at = clock.monotonic() + total_seconds
    # The refusal above proved the payload carries exactly one plain text turn
    # (raw string or the route's normalized single-user-message form).
    user_text = _single_turn_input_text(payload) or ""
    events = stream_agent_run(
        access_token,
        model=model,
        user_text=user_text,
        # One stateless turn per request: a fresh upstream conversation id per
        # dispatch, never reused and never surfaced.
        conversation_id=uuid.uuid4().hex,
        client_version=CURSOR_AGENT_CLIENT_VERSION,
        route=route,
        allow_direct_egress=allow_direct_egress,
        base_url=base_url,
        idle_timeout_seconds=idle_timeout_seconds if idle_timeout_seconds is not None else 90.0,
    )
    ids = _CursorResponseIds(created_at=int(clock.time()))
    stack = AsyncExitStack()
    try:
        # The transport owns the native egress response; closing the async
        # generator runs its cleanup, and a never-iterated body reaches the
        # same latch through ``SourceResponsesStream.aclose()``.
        stack.push_async_callback(events.aclose)
        first_event = await _next_cursor_event(
            events,
            deadline_at=deadline_at,
            total_seconds=total_seconds,
            scheduler=scheduler,
            clock=clock,
        )
    except CursorAgentError as exc:
        await _transport_stack_close(stack, scheduler=scheduler)
        if exc.code == CURSOR_AGENT_STREAM_TRUNCATED_CODE:
            # The upstream returned HTTP 200 and closed before any event.
            raise _empty_stream_error() from None
        raise cursor_transport_rejection_error(exc) from None
    except BaseException:
        # Includes the mapped total-deadline error and cancellation: a client
        # that leaves during the open still releases the transport exactly once.
        await _transport_stack_close(stack, scheduler=scheduler)
        raise

    if first_event is None:
        await _transport_stack_close(stack, scheduler=scheduler)
        raise _empty_stream_error()

    created_frame_bytes = _created_frame(ids, model).encode("utf-8")
    first_event_text: str | None = None
    if first_event.kind == "text":
        first_event_text = first_event.text or ""
        first_frame_bytes = _delta_frame(first_event_text).encode("utf-8")
    else:
        first_frame_bytes = _completed_frame(ids, model, "", first_event.usage).encode("utf-8")

    usage_holder = SourceUsageHolder()
    # The open returns with the first event in hand: the instant the source
    # proved it is producing (mirrors ``forwarding.stream_responses``).
    usage_holder.first_frame_at = clock.monotonic()
    usage_parser = SourceStreamUsageParser(usage_holder, response_shape="responses")
    transport = SourceStreamTransport(stack, scheduler=scheduler)
    body = _cursor_source_body(
        events,
        created_frame_bytes,
        first_frame_bytes,
        ids,
        model,
        usage_parser,
        transport,
        first_event_text=first_event_text,
        deadline_at=deadline_at,
        total_seconds=total_seconds,
        scheduler=scheduler,
        clock=clock,
    )
    return SourceResponsesStream(
        body=body,
        usage_holder=usage_holder,
        upstream_status_code=CURSOR_SOURCE_UPSTREAM_STATUS_CODE,
        transport=transport,
    )


async def _transport_stack_close(stack: AsyncExitStack, *, scheduler: Scheduler) -> None:
    from app.core.utils.shared_future import _await_cleanup_deferring_cancellation

    await _await_cleanup_deferring_cancellation(stack.aclose(), scheduler=scheduler)
