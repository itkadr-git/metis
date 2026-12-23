"""Unit coverage for the Grok subscription model-source adapter.

Focus: deterministic fake-relay behavior of the unactivated adapter -- eager
open that surfaces pre-stream failures before an HTTP 200, credential-safe
error mapping without body/secret echo or client API-key status substitution,
canonical full-frame SSE framing with the SSE-header/JSON-type agreement
rules, ``SourceUsageHolder`` observations through the existing parser,
truncation that ends cleanly without a terminal, the adapter-added overall
deadline on top of the relay bounds, cancellation that is never an upstream
failure, and idempotent closes including a never-started body.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from typing import Any, cast

import pytest

import app.modules.model_sources.grok as grok_module
from app.core.clients.grok import (
    GROK_STREAM_TRUNCATED_MESSAGE,
    GROK_TRANSPORT_ERROR_MESSAGE,
    GrokStreamError,
    GrokStreamEvent,
    GrokUpstreamError,
)
from app.core.clients.stream_errors import StreamEventTooLargeError, StreamIdleTimeoutError
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.core.utils.sse import extract_sse_event_type, format_sse_event, parse_sse_data_json
from app.modules.model_sources.forwarding import ModelSourceForwardingError, SourceResponsesStream, SourceUsage
from app.modules.model_sources.grok import GROK_SOURCE_PROTOCOL_FAILURE_MESSAGE, GROK_SOURCE_TOTAL_DEADLINE_SECONDS
from tests.simulation.virtual_time import VirtualClock, VirtualScheduler

pytestmark = pytest.mark.unit

_PAYLOAD: Mapping[str, JsonValue] = {"model": "grok-code-fast-1", "input": "Reply exactly: OK", "stream": True}


class _Hang:
    """Script item whose pull blocks forever (an upstream that stopped producing)."""


_HANG = _Hang()


class _FakeGrokRelay:
    """Deterministic stand-in for ``stream_grok_response``: a scripted relay.

    Script items are ``GrokStreamEvent`` records (relayed, one pull each),
    exceptions (raised at the pull), or :data:`_HANG` (the pull never
    completes). ``pulls`` counts relayed events only, ``closed`` records that
    the async generator finalized.
    """

    def __init__(self, script: Sequence[GrokStreamEvent | BaseException | _Hang]) -> None:
        self.script = list(script)
        self.pulls = 0
        self.closed = False
        self.opened_payload: Mapping[str, JsonValue] | None = None
        self.opened_kwargs: dict[str, Any] | None = None

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(grok_module, "stream_grok_response", self._relay)

    async def _relay(
        self,
        payload: Mapping[str, JsonValue],
        **kwargs: Any,
    ) -> AsyncIterator[GrokStreamEvent]:
        self.opened_payload = payload
        self.opened_kwargs = kwargs
        try:
            for item in self.script:
                if isinstance(item, BaseException):
                    raise item
                if isinstance(item, _Hang):
                    await asyncio.Event().wait()
                    continue
                self.pulls += 1
                yield item
        finally:
            self.closed = True


# -- builders ------------------------------------------------------------------


def _created(response_id: str = "resp_grok_1") -> GrokStreamEvent:
    return GrokStreamEvent(
        event_type="response.created",
        payload={"type": "response.created", "response": {"id": response_id}},
    )


def _item_added() -> GrokStreamEvent:
    return GrokStreamEvent(
        event_type="response.output_item.added",
        payload={"type": "response.output_item.added", "output_index": 0, "item": {"type": "message"}},
    )


def _delta(text: str = "hello", *, with_header: bool = True) -> GrokStreamEvent:
    payload: dict[str, JsonValue] = {"type": "response.output_text.delta", "delta": text}
    return GrokStreamEvent(event_type="response.output_text.delta" if with_header else None, payload=payload)


def _completed() -> GrokStreamEvent:
    return GrokStreamEvent(
        event_type="response.completed",
        payload={
            "type": "response.completed",
            "response": {"id": "resp_grok_1", "usage": {"input_tokens": 7, "output_tokens": 3}},
        },
    )


def _truncated() -> GrokStreamError:
    return GrokStreamError("stream_truncated", GROK_STREAM_TRUNCATED_MESSAGE)


async def _open(
    relay: _FakeGrokRelay,
    monkeypatch: pytest.MonkeyPatch,
    *,
    idle_timeout_seconds: float | None = None,
    max_event_bytes: int | None = None,
    max_stream_bytes: int | None = None,
    total_deadline_seconds: float | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> SourceResponsesStream:
    relay.install(monkeypatch)
    return await grok_module.open_grok_responses_stream(
        _PAYLOAD,
        access_token="tok",
        allow_direct_egress=True,
        idle_timeout_seconds=idle_timeout_seconds,
        max_event_bytes=max_event_bytes,
        max_stream_bytes=max_stream_bytes,
        total_deadline_seconds=total_deadline_seconds,
        scheduler=scheduler,
        clock=clock,
    )


async def _collect(body: AsyncIterator[bytes]) -> list[bytes]:
    return [chunk async for chunk in body]


def _error(exc: ModelSourceForwardingError) -> Mapping[str, JsonValue]:
    error = exc.payload["error"]
    assert is_json_mapping(error)
    return error


def _error_code(exc: ModelSourceForwardingError) -> JsonValue:
    return _error(exc)["code"]


def _virtual() -> tuple[VirtualClock, VirtualScheduler]:
    clock = VirtualClock()
    return clock, VirtualScheduler(clock)


# -- eager open ----------------------------------------------------------------


async def test_open_pulls_the_first_event_before_returning(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_created(), _delta(), _completed()])
    stream = await _open(relay, monkeypatch)

    assert relay.pulls == 1
    assert relay.closed is False
    assert stream.upstream_status_code == 200
    assert stream.usage_holder.first_frame_at is not None
    chunks = await _collect(stream.body)
    assert chunks[0].startswith(b"event: response.created")
    assert relay.pulls == 3


async def test_open_passes_the_relay_arguments_through(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_completed()])
    stream = await _open(
        relay,
        monkeypatch,
        idle_timeout_seconds=12.0,
        max_event_bytes=1024,
        max_stream_bytes=4096,
        total_deadline_seconds=60.0,
    )

    kwargs = relay.opened_kwargs
    assert kwargs is not None
    assert kwargs["access_token"] == "tok"
    assert kwargs["idle_timeout_seconds"] == 12.0
    assert kwargs["max_event_bytes"] == 1024
    assert kwargs["max_stream_bytes"] == 4096
    assert kwargs["session"] is None
    assert kwargs["route"] is None
    assert kwargs["codex_client"] is None
    assert kwargs["allow_direct_egress"] is True
    assert relay.opened_payload == _PAYLOAD
    await stream.aclose()


async def test_empty_200_stream_fails_the_open(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_truncated()])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(relay, monkeypatch)

    assert excinfo.value.status_code == 502
    assert _error_code(excinfo.value) == "invalid_upstream_response"
    assert excinfo.value.upstream_status_code == 200
    assert relay.closed


# -- pre-stream error mapping --------------------------------------------------


@pytest.mark.parametrize(
    ("code", "status", "expected_status", "expected_code"),
    [
        ("invalid_credentials", 401, 502, "model_source_credentials_error"),
        ("credential_forbidden", 403, 502, "model_source_credentials_error"),
        ("payment_required", 402, 502, "grok_payment_required"),
        ("client_version_outdated", 426, 502, "grok_client_version_outdated"),
        ("free_usage_exhausted", 429, 429, "grok_free_usage_exhausted"),
        ("rate_limited", 429, 429, "grok_rate_limited"),
        ("invalid_response", 200, 502, "invalid_upstream_response"),
        ("http_503", 503, 502, "grok_upstream_error"),
    ],
)
async def test_pre_stream_rejections_map_to_safe_forwarding_errors(
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    status: int,
    expected_status: int,
    expected_code: str,
) -> None:
    relay = _FakeGrokRelay([GrokUpstreamError(code, "Grok upstream request failed", status)])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(relay, monkeypatch)

    exc = excinfo.value
    assert exc.status_code == expected_status
    assert exc.upstream_status_code == status
    assert _error_code(exc) == expected_code
    assert _error(exc)["type"] == "upstream_error"
    assert relay.closed


async def test_transport_failure_maps_to_unreachable_without_status(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([GrokUpstreamError("transport_error", GROK_TRANSPORT_ERROR_MESSAGE)])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(relay, monkeypatch)

    exc = excinfo.value
    assert exc.status_code == 502
    assert _error_code(exc) == "model_source_unreachable"
    assert _error(exc)["message"] == GROK_TRANSPORT_ERROR_MESSAGE
    assert exc.upstream_status_code is None
    assert relay.closed


async def test_mapped_errors_never_echo_upstream_text_or_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([GrokUpstreamError("invalid_credentials", "rejected: token sk-secret-value body leak", 401)])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(relay, monkeypatch)

    rendered = str(excinfo.value.payload)
    assert "sk-secret-value" not in rendered
    assert "leak" not in rendered


# -- canonical framing ---------------------------------------------------------


async def test_body_yields_canonical_single_event_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    events = [_created(), _delta("hi"), _completed()]
    relay = _FakeGrokRelay(events)
    stream = await _open(relay, monkeypatch)

    chunks = await _collect(stream.body)
    assert len(chunks) == len(events)
    for chunk, event in zip(chunks, events, strict=True):
        assert chunk == format_sse_event(event.payload).encode("utf-8")
        assert chunk.endswith(b"\n\n")
        text = chunk.decode("utf-8")
        assert extract_sse_event_type(text) == event.payload["type"]
        assert parse_sse_data_json(text) == event.payload


async def test_non_ascii_delta_stays_intact_through_the_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_delta("Привет 🚀")])
    stream = await _open(relay, monkeypatch)

    chunks = await _collect(stream.body)
    payload = parse_sse_data_json(chunks[0].decode("utf-8"))
    assert payload is not None
    assert payload["delta"] == "Привет 🚀"
    assert stream.usage_holder.delta_chars == len("Привет 🚀")


# -- SSE header / JSON type agreement -----------------------------------------


async def test_missing_payload_type_is_filled_from_the_header(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([GrokStreamEvent(event_type="response.created", payload={"response": {"id": "r1"}})])
    stream = await _open(relay, monkeypatch)

    chunks = await _collect(stream.body)
    text = chunks[0].decode("utf-8")
    assert text.startswith("event: response.created\n")
    assert parse_sse_data_json(text) == {"type": "response.created", "response": {"id": "r1"}}
    assert stream.usage_holder.response_id == "r1"
    assert stream.usage_holder.created_envelope == {"id": "r1"}


async def test_conflicting_header_and_type_fail_the_open(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([GrokStreamEvent(event_type="response.created", payload={"type": "response.completed"})])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(relay, monkeypatch)

    exc = excinfo.value
    assert exc.status_code == 502
    assert _error_code(exc) == "invalid_upstream_response"
    assert _error(exc)["message"] == GROK_SOURCE_PROTOCOL_FAILURE_MESSAGE
    assert relay.closed


async def test_conflicting_header_and_type_fail_the_body_mid_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay(
        [
            _created(),
            GrokStreamEvent(event_type="response.created", payload={"type": "response.completed"}),
        ]
    )
    stream = await _open(relay, monkeypatch)
    agen = cast(AsyncGenerator[bytes, None], stream.body)
    first = await agen.__anext__()
    assert first.startswith(b"event: response.created")

    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await agen.__anext__()
    assert _error(excinfo.value)["message"] == GROK_SOURCE_PROTOCOL_FAILURE_MESSAGE
    assert relay.closed


async def test_headerless_and_typeless_record_is_relayed_as_a_data_only_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay = _FakeGrokRelay([GrokStreamEvent(event_type=None, payload={"error": {"message": "boom"}})])
    stream = await _open(relay, monkeypatch)

    chunks = await _collect(stream.body)
    assert chunks[0].startswith(b"data: ")
    assert extract_sse_event_type(chunks[0].decode("utf-8")) is None
    # The parser reads the typeless error record as the error terminal, like the wrapper does.
    assert stream.usage_holder.terminal_kind == "error"


async def test_non_string_payload_type_is_relayed_untouched_without_a_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay = _FakeGrokRelay([GrokStreamEvent(event_type="response.created", payload={"type": 42})])
    stream = await _open(relay, monkeypatch)

    chunks = await _collect(stream.body)
    assert chunks[0] == format_sse_event({"type": 42}).encode("utf-8")
    assert chunks[0].startswith(b"data: ")


async def test_payload_only_terminal_keeps_its_type_and_terminal_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([GrokStreamEvent(event_type=None, payload=_completed().payload)])
    stream = await _open(relay, monkeypatch)

    chunks = await _collect(stream.body)
    assert chunks[0].startswith(b"event: response.completed\n")
    assert stream.usage_holder.terminal_kind == "completed"


# -- holder observations --------------------------------------------------------


async def test_holder_records_created_item_deltas_usage_and_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_created(), _item_added(), _delta("abc"), _completed()])
    stream = await _open(relay, monkeypatch)

    chunks = await _collect(stream.body)
    assert len(chunks) == 4
    holder = stream.usage_holder
    assert holder.response_id == "resp_grok_1"
    assert holder.created_envelope == {"id": "resp_grok_1"}
    assert holder.first_output_item_seen is True
    assert holder.first_content_seen is True
    assert holder.delta_chars == 3
    assert holder.usage == SourceUsage(input_tokens=7, output_tokens=3)
    assert holder.terminal_kind == "completed"


# -- truncation -----------------------------------------------------------------


async def test_mid_stream_truncation_ends_cleanly_without_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_created(), _delta("partial"), _truncated()])
    stream = await _open(relay, monkeypatch)

    chunks = await _collect(stream.body)  # no exception: the wrapper owns the failure
    assert len(chunks) == 2
    holder = stream.usage_holder
    assert holder.terminal_kind is None
    assert holder.delta_chars == len("partial")
    await stream.aclose()
    assert relay.closed


async def test_mid_stream_transport_loss_is_an_upstream_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_created(), GrokStreamError("transport_error", GROK_TRANSPORT_ERROR_MESSAGE)])
    stream = await _open(relay, monkeypatch)

    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _collect(stream.body)
    assert excinfo.value.status_code == 502
    assert _error_code(excinfo.value) == "model_source_unreachable"
    assert relay.closed


async def test_mid_stream_relay_upstream_error_keeps_the_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    # The direct-egress relay path maps mid-stream transport loss to GrokUpstreamError.
    relay = _FakeGrokRelay([_created(), GrokUpstreamError("rate_limited", "The Grok upstream rate limit was hit", 429)])
    stream = await _open(relay, monkeypatch)

    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _collect(stream.body)
    assert excinfo.value.status_code == 429
    assert _error_code(excinfo.value) == "grok_rate_limited"
    assert excinfo.value.upstream_status_code == 429
    assert relay.closed


# -- idle, size and the overall deadline -----------------------------------------


async def test_mid_stream_idle_is_an_idle_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_created(), StreamIdleTimeoutError()])
    stream = await _open(relay, monkeypatch, idle_timeout_seconds=300.0)

    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _collect(stream.body)
    exc = excinfo.value
    assert exc.status_code == 504
    assert _error_code(exc) == "model_source_idle_timeout"
    assert exc.timeout_phase == "idle"
    assert relay.closed


async def test_oversized_first_event_fails_the_open(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([StreamEventTooLargeError(20, 10)])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(relay, monkeypatch)

    assert excinfo.value.status_code == 502
    assert _error_code(excinfo.value) == "invalid_upstream_response"
    assert "10-byte bound" in str(_error(excinfo.value)["message"])
    assert relay.closed


async def test_mid_stream_oversize_is_an_invalid_upstream_response(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_created(), StreamEventTooLargeError(20, 10)])
    stream = await _open(relay, monkeypatch)

    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _collect(stream.body)
    assert excinfo.value.status_code == 502
    assert _error_code(excinfo.value) == "invalid_upstream_response"
    assert excinfo.value.upstream_status_code == 200
    assert relay.closed


async def test_total_deadline_expires_mid_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, scheduler = _virtual()
    relay = _FakeGrokRelay([_created(), _HANG])
    stream = await _open(
        relay,
        monkeypatch,
        total_deadline_seconds=60.0,
        scheduler=scheduler,
        clock=clock,
    )
    task = scheduler.create_task(_collect(stream.body))

    await scheduler.advance(59.9)
    assert not task.done()
    await scheduler.advance(0.1)

    with pytest.raises(ModelSourceForwardingError) as excinfo:
        task.result()
    exc = excinfo.value
    assert exc.status_code == 504
    assert _error_code(exc) == "model_source_timeout"
    assert exc.timeout_phase == "total"
    assert relay.closed
    await stream.aclose()
    await scheduler.cancel_owned_tasks()


async def test_default_total_deadline_is_finite(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, scheduler = _virtual()
    relay = _FakeGrokRelay([_created(), _HANG])
    stream = await _open(relay, monkeypatch, scheduler=scheduler, clock=clock)
    task = scheduler.create_task(_collect(stream.body))

    await scheduler.advance(GROK_SOURCE_TOTAL_DEADLINE_SECONDS - 0.1)
    assert not task.done()
    await scheduler.advance(0.1)

    with pytest.raises(ModelSourceForwardingError) as excinfo:
        task.result()
    assert excinfo.value.timeout_phase == "total"
    assert relay.closed
    await stream.aclose()
    await scheduler.cancel_owned_tasks()


async def test_total_deadline_expires_during_the_open(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, scheduler = _virtual()
    relay = _FakeGrokRelay([_HANG])
    relay.install(monkeypatch)
    task = scheduler.create_task(
        grok_module.open_grok_responses_stream(
            _PAYLOAD,
            access_token="tok",
            allow_direct_egress=True,
            total_deadline_seconds=30.0,
            scheduler=scheduler,
            clock=clock,
        )
    )

    await scheduler.advance(29.9)
    assert not task.done()
    await scheduler.advance(0.1)

    with pytest.raises(ModelSourceForwardingError) as excinfo:
        task.result()
    assert excinfo.value.timeout_phase == "total"
    assert excinfo.value.status_code == 504
    assert relay.closed
    await scheduler.cancel_owned_tasks()


# -- cancellation and closes -----------------------------------------------------


async def test_body_generator_exit_is_not_an_upstream_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_created(), _delta(), _completed()])
    stream = await _open(relay, monkeypatch)

    agen = cast(AsyncGenerator[bytes, None], stream.body)
    first = await agen.__anext__()
    assert first.startswith(b"event: response.created")
    await agen.aclose()

    assert relay.closed
    assert stream.usage_holder.first_frame_at is not None


async def test_cancelled_body_is_not_an_upstream_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_created(), _HANG])
    stream = await _open(relay, monkeypatch)

    task = asyncio.ensure_future(_collect(stream.body))
    for _ in range(5):
        await asyncio.sleep(0)
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert relay.closed
    await stream.aclose()


async def test_never_started_body_still_releases_the_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_created(), _delta(), _completed()])
    stream = await _open(relay, monkeypatch)

    await stream.aclose()
    assert relay.closed
    # Idempotent: closing again is a no-op and pulls nothing further.
    await stream.aclose()
    assert relay.pulls == 1


async def test_early_close_stops_the_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_created(), _delta(), _completed()])
    stream = await _open(relay, monkeypatch)

    chunks = []
    async for chunk in stream.body:
        chunks.append(chunk)
        break
    assert len(chunks) == 1
    await stream.aclose()

    assert relay.closed
    assert relay.pulls == 1


async def test_full_relay_then_close_releases_exactly_once(monkeypatch: pytest.MonkeyPatch) -> None:
    relay = _FakeGrokRelay([_created(), _completed()])
    stream = await _open(relay, monkeypatch)

    chunks = await _collect(stream.body)
    assert len(chunks) == 2
    await stream.aclose()
    await stream.aclose()
    assert relay.pulls == 2
