"""Unit tests for the Gemini Code Assist -> Responses stream bridge.

The transport is replaced one layer down (``stream_generate_content`` /
``generate_content``), so the bridge's eager open, the projector's canonical
Responses projection, the overall deadline, the typed refusal passthrough, the
credential-safe error mappings and the response-release discipline all run for
real against scripted wrapped frames. No network, no production credentials.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

import pytest

import app.modules.model_sources.gemini as gemini_adapter
from app.core.clients.gemini_code_assist import (
    GeminiCodeAssistStreamError,
    GeminiCodeAssistUpstreamError,
    code_assist_response_from_payload,
    code_assist_stream_event_from_payload,
)
from app.core.clients.stream_errors import StreamEventTooLargeError, StreamIdleTimeoutError
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.core.utils.sse import extract_sse_event_type, parse_sse_data_json
from app.modules.model_sources.forwarding import (
    ModelSourceForwardingError,
    SourceResponsesStream,
)
from tests.simulation.virtual_time import VirtualClock, VirtualScheduler

pytestmark = pytest.mark.unit

UPSTREAM_MODEL = "gemini-3-pro-preview"
PUBLIC_MODEL = "gemini/pro"
ACCESS_PLAIN = "ya29.unit-access-token"
_WIRE_PAYLOAD: dict[str, JsonValue] = {"model": PUBLIC_MODEL, "input": "Reply exactly: OK", "stream": True}


# -- scripted transport -----------------------------------------------------------------------


class _FakeRelay:
    """Deterministic stand-in for ``stream_generate_content``.

    Scripts are lists: each element is consumed for one *open attempt* and
    holds the wrapped frames of that stream (validated
    ``GeminiCodeAssistStreamEvent`` records or exceptions raised at the pull).
    ``calls`` records every open's wire arguments; ``closed`` counts generator
    teardowns; ``pulled`` counts consumed frames.
    """

    def __init__(self, attempts: Sequence[Sequence[Any]]) -> None:
        self.attempts = [list(attempt) for attempt in attempts]
        self.calls: list[dict[str, Any]] = []
        self.closed = 0
        self.pulled = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = self

        def factory(payload: dict[str, JsonValue], **kwargs: Any) -> AsyncIterator[Any]:
            fake.calls.append({"payload": payload, **kwargs})
            script = fake.attempts[len(fake.calls) - 1] if len(fake.calls) <= len(fake.attempts) else []

            async def run() -> AsyncIterator[Any]:
                try:
                    for item in script:
                        fake.pulled += 1
                        if isinstance(item, BaseException):
                            raise item
                        yield item
                finally:
                    fake.closed += 1

            return run()

        monkeypatch.setattr(gemini_adapter, "stream_generate_content", factory)


def _wrapped(
    text: str | None = "hi",
    *,
    finish: str | None = None,
    usage: dict[str, JsonValue] | None = None,
    blocked: str | None = None,
    thought: str | None = None,
) -> dict[str, JsonValue]:
    """One wrapped Code Assist response frame (converter.ts envelope)."""
    response: dict[str, JsonValue] = {}
    parts: list[JsonValue] = []
    if thought is not None:
        parts.append({"text": thought, "thought": True})
    if text is not None:
        parts.append({"text": text})
    candidate: dict[str, JsonValue] = {"index": 0}
    if parts:
        candidate["content"] = {"role": "model", "parts": parts}
    if finish is not None:
        candidate["finishReason"] = finish
    response["candidates"] = [candidate]
    if usage is not None:
        response["usageMetadata"] = usage
    if blocked is not None:
        response["promptFeedback"] = {"blockReason": blocked}
    return {"response": response, "traceId": "trace-1"}


def _event(wrapped: dict[str, JsonValue]) -> Any:
    return code_assist_stream_event_from_payload(wrapped)


_SUCCESS_ATTEMPT = [
    _event(_wrapped("hello ")),
    _event(_wrapped("world")),
    _event(
        _wrapped(
            text=None, finish="STOP", usage={"promptTokenCount": 11, "candidatesTokenCount": 7, "totalTokenCount": 18}
        )
    ),
]


def _success_relay() -> _FakeRelay:
    return _FakeRelay([_SUCCESS_ATTEMPT])


async def _open(
    fake: _FakeRelay,
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, JsonValue] | None = None,
    *,
    idle_timeout_seconds: float | None = None,
    total_deadline_seconds: float | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
    route: Any = None,
) -> SourceResponsesStream:
    fake.install(monkeypatch)
    return await gemini_adapter.open_gemini_responses_stream(
        dict(_WIRE_PAYLOAD if payload is None else payload),
        access_token=ACCESS_PLAIN,
        model=UPSTREAM_MODEL,
        public_model=PUBLIC_MODEL,
        project="proj-7",
        route=route,
        allow_direct_egress=route is None,
        idle_timeout_seconds=idle_timeout_seconds,
        total_deadline_seconds=total_deadline_seconds,
        scheduler=scheduler,
        clock=clock,
    )


async def _collect(body: AsyncIterator[bytes]) -> list[bytes]:
    return [chunk async for chunk in body]


def _frames(chunks: list[bytes]) -> list[tuple[str | None, dict[str, JsonValue]]]:
    decoded = b"".join(chunks).decode("utf-8")
    frames: list[tuple[str | None, dict[str, JsonValue]]] = []
    for block in decoded.split("\n\n"):
        if not block.strip():
            continue
        event_type = extract_sse_event_type(block)
        payload = parse_sse_data_json(block)
        assert isinstance(payload, dict)
        frames.append((event_type, payload))
    return frames


def _error(exc: ModelSourceForwardingError) -> Mapping[str, JsonValue]:
    error = exc.payload["error"]
    assert is_json_mapping(error)
    return error


async def _consume_and_fail(stream: SourceResponsesStream) -> ModelSourceForwardingError:
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        async for _chunk in stream.body:
            pass
    return excinfo.value


# -- the eager open and the canonical projection -----------------------------------------------


async def test_open_pulls_first_frames_before_returning(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _success_relay()
    stream = await _open(fake, monkeypatch)
    assert len(fake.calls) == 1
    assert fake.pulled == 1
    frames = _frames(await _collect(stream.body))
    assert [event_type for event_type, _payload in frames] == [
        "response.created",
        "response.output_item.added",
        "response.content_part.added",
        "response.output_text.delta",
        "response.output_text.delta",
        "response.output_text.done",
        "response.content_part.done",
        "response.output_item.done",
        "response.completed",
    ]
    created = frames[0][1]
    created_response = created["response"]
    assert is_json_mapping(created_response)
    assert created_response["model"] == PUBLIC_MODEL


async def test_stream_success_projects_terminal_and_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _success_relay()
    stream = await _open(fake, monkeypatch)
    frames = _frames(await _collect(stream.body))
    terminal = frames[-1][1]
    assert terminal["type"] == "response.completed"
    response = terminal["response"]
    assert is_json_mapping(response)
    assert response["status"] == "completed"
    assert response["model"] == PUBLIC_MODEL
    assert response["output_text"] == "hello world"
    usage = response["usage"]
    assert is_json_mapping(usage)
    assert usage["input_tokens"] == 11
    assert usage["output_tokens"] == 7
    assert stream.usage_holder.terminal_kind == "completed"
    assert stream.usage_holder.usage is not None
    assert stream.usage_holder.usage.input_tokens == 11
    assert stream.usage_holder.usage.output_tokens == 7
    assert stream.upstream_status_code == 200


async def test_envelope_carries_upstream_model_and_project(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _success_relay()
    await _open(fake, monkeypatch)
    envelope = fake.calls[0]["payload"]
    assert envelope["model"] == UPSTREAM_MODEL
    assert envelope["project"] == "proj-7"
    assert isinstance(envelope["user_prompt_id"], str) and envelope["user_prompt_id"]
    request = envelope["request"]
    assert isinstance(request["session_id"], str) and request["session_id"]
    assert isinstance(request["contents"], list) and request["contents"]
    # The public id never reaches the wire.
    assert PUBLIC_MODEL not in json.dumps(envelope)
    assert fake.calls[0]["allow_direct_egress"] is True


async def test_payload_refusal_fails_before_the_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRelay([_SUCCESS_ATTEMPT])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(fake, monkeypatch, {**_WIRE_PAYLOAD, "tools": [{"type": "web_search"}]})
    assert _error(excinfo.value)["code"] == "model_source_tools_unsupported"
    assert excinfo.value.status_code == 400
    assert fake.calls == []


async def test_empty_stream_fails_the_open(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRelay([[]])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(fake, monkeypatch)
    error = _error(excinfo.value)
    assert error["code"] == "invalid_upstream_response"
    assert excinfo.value.status_code == 502
    assert excinfo.value.upstream_status_code == 200
    assert fake.closed == 1


async def test_non_response_frames_do_not_stall_the_open(monkeypatch: pytest.MonkeyPatch) -> None:
    bookkeeping = code_assist_stream_event_from_payload({"traceId": "t"})
    fake = _FakeRelay([[bookkeeping, _event(_wrapped("hi", finish="STOP"))]])
    stream = await _open(fake, monkeypatch)
    frames = _frames(await _collect(stream.body))
    assert frames[-1][0] == "response.completed"


async def test_mid_stream_truncation_ends_cleanly_without_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRelay([[_event(_wrapped("partial "))]])
    stream = await _open(fake, monkeypatch)
    frames = _frames(await _collect(stream.body))
    assert frames
    assert all(event_type != "response.completed" for event_type, _payload in frames)
    assert stream.usage_holder.terminal_kind is None
    assert fake.closed == 1


async def test_blocked_prompt_projects_incomplete_with_content_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRelay(
        [[_event(_wrapped(text=None, blocked="SAFETY", usage={"promptTokenCount": 5, "totalTokenCount": 5}))]]
    )
    outcome = gemini_adapter.GeminiStreamOutcome()
    fake.install(monkeypatch)
    stream = await gemini_adapter.open_gemini_responses_stream(
        dict(_WIRE_PAYLOAD),
        access_token=ACCESS_PLAIN,
        model=UPSTREAM_MODEL,
        public_model=PUBLIC_MODEL,
        project="proj-7",
        allow_direct_egress=True,
        outcome=outcome,
    )
    frames = _frames(await _collect(stream.body))
    terminal = frames[-1][1]
    assert terminal["type"] == "response.incomplete"
    response = terminal["response"]
    assert is_json_mapping(response)
    assert response["incomplete_details"] == {"reason": "content_filter"}
    assert outcome.terminal == "content_filter"
    assert stream.usage_holder.terminal_kind == "incomplete"


async def test_max_tokens_projects_incomplete_with_the_length_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRelay(
        [
            [
                _event(_wrapped("trunc", finish="MAX_TOKENS", usage={"promptTokenCount": 9, "totalTokenCount": 9})),
            ]
        ]
    )
    outcome = gemini_adapter.GeminiStreamOutcome()
    fake.install(monkeypatch)
    stream = await gemini_adapter.open_gemini_responses_stream(
        dict(_WIRE_PAYLOAD),
        access_token=ACCESS_PLAIN,
        model=UPSTREAM_MODEL,
        public_model=PUBLIC_MODEL,
        project="proj-7",
        allow_direct_egress=True,
        outcome=outcome,
    )
    frames = _frames(await _collect(stream.body))
    terminal = frames[-1][1]
    response = terminal["response"]
    assert is_json_mapping(response)
    assert response["incomplete_details"] == {"reason": "max_output_tokens"}
    assert outcome.terminal == "max_output_tokens"


# -- the fixed, credential-safe rejection table -------------------------------------------------


@pytest.mark.parametrize(
    ("code", "expected_status", "expected_code"),
    [
        pytest.param("invalid_credentials", 502, "model_source_credentials_error", id="credentials"),
        pytest.param("credential_forbidden", 502, "model_source_credentials_error", id="forbidden"),
        pytest.param("quota_exhausted", 429, "gemini_quota_exhausted", id="quota"),
        pytest.param("rate_limited", 429, "gemini_rate_limited", id="rate"),
        pytest.param("transport_error", 502, "model_source_unreachable", id="transport"),
        pytest.param("invalid_response", 502, "invalid_upstream_response", id="protocol"),
        pytest.param("operation_timeout", 502, "gemini_onboarding_timeout", id="lro-timeout"),
    ],
)
async def test_pre_stream_rejections_map_to_safe_forwarding_errors(
    monkeypatch: pytest.MonkeyPatch, code: str, expected_status: int, expected_code: str
) -> None:
    fake = _FakeRelay([[GeminiCodeAssistUpstreamError(code, "fixed message", 401)]])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(fake, monkeypatch)
    error = _error(excinfo.value)
    assert error["code"] == expected_code
    assert excinfo.value.status_code == expected_status
    # The typed rejection surfaces at the first pull, after the open; the
    # generator teardown still released the relay exactly once.
    assert fake.closed == 1


async def test_mid_stream_transport_loss_maps_to_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRelay([[_event(_wrapped("partial ")), GeminiCodeAssistStreamError("transport_error", "fixed message")]])
    stream = await _open(fake, monkeypatch)
    error = await _consume_and_fail(stream)
    assert _error(error)["code"] == "model_source_unreachable"
    assert error.status_code == 502
    assert fake.closed == 1


async def test_first_frame_idle_is_a_first_frame_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRelay([[StreamIdleTimeoutError()]])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(fake, monkeypatch)
    error = _error(excinfo.value)
    assert error["code"] == "model_source_timeout"
    assert excinfo.value.timeout_phase == "first_frame"
    assert fake.closed == 1


async def test_mid_stream_idle_is_an_idle_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRelay([[_event(_wrapped("partial ")), StreamIdleTimeoutError()]])
    stream = await _open(fake, monkeypatch, idle_timeout_seconds=90.0)
    error = await _consume_and_fail(stream)
    assert _error(error)["code"] == "model_source_idle_timeout"
    assert error.status_code == 504
    assert error.timeout_phase == "idle"
    assert fake.closed == 1


async def test_mid_stream_oversize_is_an_invalid_upstream_response(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRelay([[_event(_wrapped("partial ")), StreamEventTooLargeError(10, 5)]])
    stream = await _open(fake, monkeypatch)
    error = await _consume_and_fail(stream)
    assert _error(error)["code"] == "invalid_upstream_response"
    assert fake.closed == 1


async def test_total_deadline_expires_the_body(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = VirtualClock()
    scheduler = VirtualScheduler(clock)
    fake = _FakeRelay([[_event(_wrapped("partial ")), _event(_wrapped("more")), _event(_wrapped(finish="STOP"))]])
    stream = await _open(fake, monkeypatch, total_deadline_seconds=600.0, scheduler=scheduler, clock=clock)
    await scheduler.advance(601.0)
    error = await _consume_and_fail(stream)
    assert _error(error)["code"] == "model_source_timeout"
    assert error.timeout_phase == "total"
    assert fake.closed == 1


async def test_total_deadline_expires_a_silent_open(monkeypatch: pytest.MonkeyPatch) -> None:
    class _HangingRelay(_FakeRelay):
        def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
            fake = self

            def factory(payload: dict[str, JsonValue], **kwargs: Any) -> AsyncIterator[Any]:
                fake.calls.append({"payload": payload, **kwargs})

                async def run() -> AsyncIterator[Any]:
                    try:
                        await asyncio.sleep(3600)
                        yield _event(_wrapped("hi"))  # pragma: no cover - never reached
                    finally:
                        fake.closed += 1

                return run()

            monkeypatch.setattr(gemini_adapter, "stream_generate_content", factory)

    clock = VirtualClock()
    scheduler = VirtualScheduler(clock)
    fake = _HangingRelay([[_event(_wrapped("hi"))]])
    task = scheduler.create_task(
        _open(fake, monkeypatch, total_deadline_seconds=600.0, scheduler=scheduler, clock=clock)
    )
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        while not task.done():
            # The virtual total clock expires the open's bounded wait without
            # real seconds; the deadline fires once the wait's own timer is due.
            await scheduler.advance(100.0)
        await task
    error = _error(excinfo.value)
    assert error["code"] == "model_source_timeout"
    assert excinfo.value.timeout_phase == "total"
    assert fake.closed == 1


# -- the release discipline ---------------------------------------------------------------------


async def test_aclose_before_body_iteration_closes_the_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _success_relay()
    stream = await _open(fake, monkeypatch)
    await stream.aclose()
    await asyncio.sleep(0)
    assert fake.closed == 1


async def test_early_consumer_exit_closes_the_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _success_relay()
    stream = await _open(fake, monkeypatch)
    async for _chunk in stream.body:
        break
    await stream.aclose()
    await asyncio.sleep(0)
    assert fake.closed == 1


async def test_cancellation_propagates_without_a_mapped_error(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _success_relay()
    stream = await _open(fake, monkeypatch)

    async def consume() -> None:
        async for _chunk in stream.body:
            await asyncio.sleep(0)

    task = asyncio.ensure_future(consume())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The consumer's cancellation released the body latch through its own
    # close task; the idempotent aclose awaits its completion.
    await stream.aclose()
    assert fake.closed == 1


# -- the non-streaming native exchange ----------------------------------------------------------


class _FakeGenerate:
    """Deterministic stand-in for ``generate_content``."""

    def __init__(self, wrapped: dict[str, JsonValue] | None = None, error: Exception | None = None) -> None:
        self.wrapped = wrapped
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = self

        async def call(payload: dict[str, JsonValue], **kwargs: Any) -> Any:
            fake.calls.append({"payload": payload, **kwargs})
            if fake.error is not None:
                raise fake.error
            assert fake.wrapped is not None
            return code_assist_response_from_payload(fake.wrapped)

        monkeypatch.setattr(gemini_adapter, "generate_content", call)


async def test_completion_projects_one_complete_response(monkeypatch: pytest.MonkeyPatch) -> None:
    generate = _FakeGenerate(
        _wrapped("final answer", finish="STOP", usage={"promptTokenCount": 4, "candidatesTokenCount": 2})
    )
    generate.install(monkeypatch)
    completion = await gemini_adapter.complete_gemini_response(
        dict(_WIRE_PAYLOAD),
        access_token=ACCESS_PLAIN,
        model=UPSTREAM_MODEL,
        public_model=PUBLIC_MODEL,
        project="proj-7",
        allow_direct_egress=True,
    )
    assert completion.payload["status"] == "completed"
    assert completion.payload["model"] == PUBLIC_MODEL
    assert completion.payload["output_text"] == "final answer"
    assert completion.usage is not None and completion.usage.input_tokens == 4
    assert completion.upstream_status_code == 200
    envelope = generate.calls[0]["payload"]
    assert envelope["model"] == UPSTREAM_MODEL
    assert envelope["project"] == "proj-7"
    assert generate.calls[0]["allow_direct_egress"] is True
    assert PUBLIC_MODEL not in json.dumps(envelope)


async def test_completion_rejections_map_to_safe_forwarding_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    generate = _FakeGenerate(error=GeminiCodeAssistUpstreamError("invalid_credentials", "fixed message", 401))
    generate.install(monkeypatch)
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await gemini_adapter.complete_gemini_response(
            dict(_WIRE_PAYLOAD),
            access_token=ACCESS_PLAIN,
            model=UPSTREAM_MODEL,
            public_model=PUBLIC_MODEL,
            allow_direct_egress=True,
        )
    assert _error(excinfo.value)["code"] == "model_source_credentials_error"
    assert excinfo.value.status_code == 502


async def test_mapped_errors_never_echo_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeRelay([[GeminiCodeAssistUpstreamError("invalid_credentials", "fixed", 401)]])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(fake, monkeypatch)
    rendered = json.dumps(excinfo.value.payload)
    assert ACCESS_PLAIN not in rendered
    assert "fixed" not in rendered
