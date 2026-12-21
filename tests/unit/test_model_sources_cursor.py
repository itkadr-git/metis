"""Unit tests for the Cursor subscription adapter and serving opener.

The transport is replaced one layer down (``stream_agent_run``), so the
adapter's Responses projection, the typed refusal table, the credential-safe
error mappings and the serving opener's account/route/refresh/health
discipline all run for real against scripted events.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, cast

import pytest

import app.modules.model_sources.cursor as cursor_adapter
import app.modules.model_sources.cursor_serving as cursor_serving
from app.core.clients.cursor import CursorClientError
from app.core.clients.cursor_agent import (
    CURSOR_AGENT_TRANSPORT_ERROR_MESSAGE,
    CursorAgentError,
    CursorAgentEvent,
    CursorAgentUsage,
)
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_mapping
from app.core.utils.sse import extract_sse_event_type, parse_sse_data_json
from app.modules.account_providers.serving import (
    ProviderAccountCredentials,
    ServingFailureKind,
    ServingLease,
)
from app.modules.model_sources.forwarding import ModelSourceForwardingError, SourceResponsesStream

pytestmark = pytest.mark.unit

UPSTREAM_MODEL = "cursor-composer-1"
_PLAIN_PAYLOAD: dict[str, JsonValue] = {"model": UPSTREAM_MODEL, "input": "Reply exactly: OK", "stream": True}
ACCESS_PLAIN = "cursor-access-plain"
REFRESH_PLAIN = "crsr-unit-durable-key"
ACCOUNT_KEY = "cursor-account-1"


# -- scripted transport -----------------------------------------------------------------------


class _FakeAgentRun:
    """Deterministic stand-in for ``stream_agent_run``: a scripted event generator.

    Scripts are lists: each element is consumed for one *open attempt* and
    holds the events of that run (``CursorAgentEvent`` records or exceptions
    raised at the pull). ``calls`` records every dispatch's wire arguments.
    """

    def __init__(self, attempts: Sequence[Sequence[CursorAgentEvent | BaseException]]) -> None:
        self.attempts = [list(attempt) for attempt in attempts]
        self.calls: list[dict[str, Any]] = []
        self.closed = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = self

        def factory(*args: Any, **kwargs: Any) -> AsyncIterator[CursorAgentEvent]:
            fake.calls.append({"access_token": args[0] if args else kwargs["access_token"], **kwargs})
            script = fake.attempts[len(fake.calls) - 1] if len(fake.calls) <= len(fake.attempts) else []

            async def run() -> AsyncIterator[CursorAgentEvent]:
                try:
                    for item in script:
                        if isinstance(item, BaseException):
                            raise item
                        yield item
                    while True:
                        # A clean transport end without the terminal frame:
                        # mirrors the real stream_truncated close.
                        raise CursorAgentError("stream_truncated", "closed without a terminal")
                finally:
                    fake.closed += 1

            return run()

        monkeypatch.setattr(cursor_adapter, "stream_agent_run", factory)


def _text(text: str) -> CursorAgentEvent:
    return CursorAgentEvent(kind="text", text=text)


def _turn_ended(**tokens: int) -> CursorAgentEvent:
    usage = CursorAgentUsage(
        input_tokens=tokens.get("input_tokens"),
        output_tokens=tokens.get("output_tokens"),
        cache_read_tokens=tokens.get("cache_read_tokens"),
        cache_write_tokens=tokens.get("cache_write_tokens"),
        reasoning_tokens=tokens.get("reasoning_tokens"),
    )
    return CursorAgentEvent(kind="turn_ended", usage=usage)


_SUCCESS_ATTEMPT = [_text("hello "), _text("world"), _turn_ended(input_tokens=11, output_tokens=7, cache_read_tokens=3)]


def _success_run() -> _FakeAgentRun:
    return _FakeAgentRun([_SUCCESS_ATTEMPT])


async def _open(
    fake: _FakeAgentRun,
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, JsonValue] | None = None,
    *,
    idle_timeout_seconds: float | None = None,
    total_deadline_seconds: float | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> SourceResponsesStream:
    fake.install(monkeypatch)
    return await cursor_adapter.open_cursor_responses_stream(
        dict(_PLAIN_PAYLOAD if payload is None else payload),
        access_token=ACCESS_PLAIN,
        model=UPSTREAM_MODEL,
        allow_direct_egress=True,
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


# -- the capability refusal table ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "expected_code"),
    [
        pytest.param(
            {
                "input": [
                    {"role": "user", "content": [{"type": "input_text", "text": "hi"}]},
                    {"role": "assistant", "content": [{"type": "output_text", "text": "past"}]},
                ]
            },
            "model_source_history_unsupported",
            id="history",
        ),
        pytest.param(
            {"input": [{"role": "user", "content": [{"type": "input_file", "file_id": "file_1"}]}]},
            "model_source_history_unsupported",
            id="file_part",
        ),
        pytest.param({"input": "  "}, "model_source_invalid_request", id="blank"),
        pytest.param({"input": "hi", "tools": [{"type": "web_search"}]}, "model_source_tools_unsupported", id="tools"),
        pytest.param({"input": "hi", "tool_choice": "auto"}, "model_source_tools_unsupported", id="tool_choice"),
        pytest.param(
            {"input": "hi", "instructions": "be brief"}, "model_source_system_prompt_unsupported", id="instructions"
        ),
        pytest.param(
            {"input": "hi", "conversation": "conv_1"}, "model_source_continuity_unsupported", id="conversation"
        ),
    ],
)
def test_refusal_rejects_unsupported_shapes(payload: dict[str, JsonValue], expected_code: str) -> None:
    error = cursor_adapter.cursor_source_payload_refusal({**_PLAIN_PAYLOAD, **payload})
    assert error is not None
    assert error.status_code == 400
    assert _error(error)["code"] == expected_code
    assert _error(error)["type"] == "invalid_request_error"


@pytest.mark.parametrize("stream", [True, False, None], ids=["stream", "non_stream", "unset"])
def test_refusal_allows_plain_text_turns(stream: bool | None) -> None:
    payload = {**_PLAIN_PAYLOAD}
    if stream is None:
        payload.pop("stream")
    else:
        payload["stream"] = stream
    assert cursor_adapter.cursor_source_payload_refusal(payload) is None


def test_refusal_allows_the_normalized_single_user_message_form() -> None:
    """The route normalizes ``input: "hi"`` into one user message; that is the same turn."""
    payload: dict[str, JsonValue] = {
        **_PLAIN_PAYLOAD,
        "input": [{"role": "user", "content": [{"type": "input_text", "text": "Reply exactly: OK"}]}],
    }
    assert cursor_adapter.cursor_source_payload_refusal(payload) is None


# -- eager open and the Responses projection ------------------------------------------------------


async def test_open_pulls_the_first_event_before_returning(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _success_run()
    stream = await _open(fake, monkeypatch)
    assert len(fake.calls) == 1
    assert stream.usage_holder.first_frame_at is not None
    assert stream.upstream_status_code == 200
    frames = _frames(await _collect(stream.body))
    assert [event_type for event_type, _payload in frames] == [
        "response.created",
        "response.output_text.delta",
        "response.output_text.delta",
        "response.completed",
    ]


async def test_body_yields_canonical_created_delta_completed_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _success_run()
    stream = await _open(fake, monkeypatch)
    frames = _frames(await _collect(stream.body))
    created = frames[0][1]["response"]
    assert isinstance(created, dict)
    assert created["status"] == "in_progress"
    assert created["model"] == UPSTREAM_MODEL
    assert stream.usage_holder.response_id == created["id"]
    assert frames[1][1]["delta"] == "hello "
    assert frames[2][1]["delta"] == "world"
    completed = frames[3][1]["response"]
    assert isinstance(completed, dict)
    assert completed["status"] == "completed"
    assert completed["output_text"] == "hello world"
    usage = completed["usage"]
    assert isinstance(usage, dict)
    assert usage["input_tokens"] == 11
    assert usage["output_tokens"] == 7
    assert usage["total_tokens"] == 18
    details = usage["input_tokens_details"]
    assert isinstance(details, dict)
    assert details["cached_tokens"] == 3
    # The holder's observations are at least as current as the bytes yielded.
    assert stream.usage_holder.terminal_kind == "completed"
    assert stream.usage_holder.delta_chars == len("hello world")
    assert stream.usage_holder.usage is not None
    assert stream.usage_holder.usage.input_tokens == 11
    assert stream.usage_holder.usage.output_tokens == 7


async def test_open_passes_the_transport_arguments_through(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _success_run()
    await _open(fake, monkeypatch, idle_timeout_seconds=33.0)
    call = fake.calls[0]
    assert call["access_token"] == ACCESS_PLAIN
    assert call["model"] == UPSTREAM_MODEL
    assert call["user_text"] == "Reply exactly: OK"
    assert call["conversation_id"]
    assert call["client_version"] == cursor_adapter.CURSOR_AGENT_CLIENT_VERSION
    assert call["route"] is None
    assert call["allow_direct_egress"] is True
    assert call["idle_timeout_seconds"] == 33.0


async def test_empty_turn_completes_without_deltas(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeAgentRun([[_turn_ended()]])
    stream = await _open(fake, monkeypatch)
    frames = _frames(await _collect(stream.body))
    assert [event_type for event_type, _payload in frames] == ["response.created", "response.completed"]
    completed = frames[1][1]["response"]
    assert isinstance(completed, dict)
    assert completed["output_text"] == ""
    assert stream.usage_holder.terminal_kind == "completed"


async def test_truncation_before_the_first_event_fails_the_open(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeAgentRun([[CursorAgentError("stream_truncated", "closed without a terminal")]])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(fake, monkeypatch)
    error = _error(excinfo.value)
    assert error["code"] == "invalid_upstream_response"
    assert excinfo.value.upstream_status_code == 200


async def test_mid_stream_truncation_ends_cleanly_without_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeAgentRun([[_text("partial"), CursorAgentError("stream_truncated", "closed without a terminal")]])
    stream = await _open(fake, monkeypatch)
    frames = _frames(await _collect(stream.body))
    assert [event_type for event_type, _payload in frames] == [
        "response.created",
        "response.output_text.delta",
    ]
    assert stream.usage_holder.terminal_kind is None


async def test_mid_stream_interaction_refusal_maps_mid_body(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeAgentRun(
        [[_text("partial"), CursorAgentError("unsupported_exec", "exec requested")]],
    )
    stream = await _open(fake, monkeypatch)
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _collect(stream.body)
    error = _error(excinfo.value)
    assert error["code"] == "cursor_interaction_unsupported"


async def test_mapped_errors_never_echo_upstream_text_or_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeAgentRun(
        [[CursorAgentError("unauthenticated", f"token {ACCESS_PLAIN} rejected: hostile detail")]],
    )
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(fake, monkeypatch)
    error = _error(excinfo.value)
    assert error["code"] == "model_source_credentials_error"
    assert error["message"] == "The Cursor subscription credentials were rejected by the Cursor upstream"
    assert ACCESS_PLAIN not in str(excinfo.value)


@pytest.mark.parametrize(
    ("transport_code", "expected_status", "expected_code"),
    [
        pytest.param("transport_error", 502, "model_source_unreachable", id="transport"),
        pytest.param("capability_unavailable", 502, "model_source_unreachable", id="capability"),
        pytest.param("unauthenticated", 502, "model_source_credentials_error", id="unauthenticated"),
        pytest.param("permission_denied", 502, "model_source_credentials_error", id="permission"),
        pytest.param("resource_exhausted", 429, "cursor_rate_limited", id="rate_limited"),
        pytest.param("unsupported_exec", 502, "cursor_interaction_unsupported", id="exec"),
        pytest.param("invalid_response", 502, "invalid_upstream_response", id="protocol"),
        pytest.param("idle_timeout", 504, "model_source_idle_timeout", id="idle"),
        pytest.param("http_401", 502, "model_source_credentials_error", id="http401"),
        pytest.param("http_403", 502, "model_source_credentials_error", id="http403"),
        pytest.param("http_429", 429, "cursor_rate_limited", id="http429"),
        pytest.param("http_500", 502, "cursor_upstream_error", id="http500"),
        pytest.param("unknown_code", 502, "cursor_upstream_error", id="generic"),
    ],
)
async def test_pre_stream_rejections_map_to_safe_forwarding_errors(
    monkeypatch: pytest.MonkeyPatch,
    transport_code: str,
    expected_status: int,
    expected_code: str,
) -> None:
    fake = _FakeAgentRun([[CursorAgentError(transport_code, f"boom {ACCESS_PLAIN}")]])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(fake, monkeypatch)
    assert excinfo.value.status_code == expected_status
    assert _error(excinfo.value)["code"] == expected_code
    assert ACCESS_PLAIN not in str(excinfo.value)


async def test_transport_error_keeps_the_fixed_transport_message(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeAgentRun([[CursorAgentError("transport_error", "x")]])
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await _open(fake, monkeypatch)
    assert _error(excinfo.value)["message"] == CURSOR_AGENT_TRANSPORT_ERROR_MESSAGE


# -- serving opener: account, route, refresh, health ---------------------------------------------


class _FakeServingPool:
    """Records the settlement verdicts the opener reports for the leased account."""

    def __init__(self, lease: ServingLease | None, *, error: Exception | None = None) -> None:
        self._lease = lease
        self._error = error
        self.acquire_calls = 0
        self.settlements: list[str] = []

    async def acquire(self, provider: Any) -> ServingLease | None:
        del provider
        self.acquire_calls += 1
        if self._error is not None:
            raise self._error
        return self._lease

    def report_success(self, lease: ServingLease) -> None:
        self.settlements.append("success")

    def release(self, lease: ServingLease) -> None:
        self.settlements.append("release")

    def report_failure(self, lease: ServingLease, kind: ServingFailureKind) -> timedelta:
        del lease
        self.settlements.append(f"failure:{kind.value}")
        return timedelta(seconds=30)

    async def report_auth_rejected(self, lease: ServingLease) -> bool:
        self.settlements.append("auth_rejected")
        return True


def _lease(*, refresh: str | None = REFRESH_PLAIN, access: str = ACCESS_PLAIN) -> ServingLease:
    return ServingLease(
        provider_key="cursor",
        account_key=ACCOUNT_KEY,
        credentials=ProviderAccountCredentials(access_token=access, refresh_token=refresh, id_token=None),
        expected_access_token_encrypted=b"enc",
        expected_last_refresh=datetime(2026, 1, 1),
    )


async def _open_serving(
    fake: _FakeAgentRun,
    monkeypatch: pytest.MonkeyPatch,
    pool: _FakeServingPool,
    payload: dict[str, JsonValue] | None = None,
    *,
    exchange_error: Exception | None = None,
    exchanged_token: str = "cursor-access-refreshed",
) -> Any:
    fake.install(monkeypatch)
    monkeypatch.setattr(cursor_serving, "_pool", pool)
    monkeypatch.setattr(cursor_serving, "resolve_upstream_route", _fake_route_resolver())

    async def fake_exchange(api_key: str, **kwargs: Any) -> Any:
        pool.settlements.append(f"exchange:{api_key}")
        if exchange_error is not None:
            raise exchange_error

        class _Exchanged:
            access_token = exchanged_token

        return _Exchanged()

    monkeypatch.setattr(cursor_serving, "exchange_user_api_key", fake_exchange)
    return payload


def _fake_route_resolver() -> Any:
    async def resolve(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        return None

    return resolve


async def test_serving_refuses_unsupported_payload_before_acquiring(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    fake = _success_run()
    await _open_serving(fake, monkeypatch, pool)
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await cursor_serving.open_cursor_source_stream({**_PLAIN_PAYLOAD, "tools": [{"type": "web_search"}]})
    assert _error(excinfo.value)["code"] == "model_source_tools_unsupported"
    assert pool.acquire_calls == 0
    assert fake.calls == []


async def test_serving_empty_pool_answers_503_without_route_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(None)
    fake = _success_run()
    await _open_serving(fake, monkeypatch, pool)
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await cursor_serving.open_cursor_source_stream(dict(_PLAIN_PAYLOAD))
    assert excinfo.value.status_code == 503
    assert _error(excinfo.value)["code"] == "cursor_no_active_account"
    assert fake.calls == []


async def test_serving_success_terminal_credits_the_account(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    fake = _success_run()
    await _open_serving(fake, monkeypatch, pool)
    stream = await cursor_serving.open_cursor_source_stream(dict(_PLAIN_PAYLOAD))
    frames = _frames(await _collect(stream.body))
    assert frames[-1][0] == "response.completed"
    assert pool.acquire_calls == 1
    assert pool.settlements == ["success"]
    assert fake.calls[0]["access_token"] == ACCESS_PLAIN


async def test_serving_credential_rejection_exchanges_once_and_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    fake = _FakeAgentRun(
        [
            [CursorAgentError("unauthenticated", "rejected")],
            _SUCCESS_ATTEMPT,
        ]
    )
    await _open_serving(fake, monkeypatch, pool)
    stream = await cursor_serving.open_cursor_source_stream(dict(_PLAIN_PAYLOAD))
    frames = _frames(await _collect(stream.body))
    assert frames[-1][0] == "response.completed"
    assert len(fake.calls) == 2
    assert fake.calls[0]["access_token"] == ACCESS_PLAIN
    assert fake.calls[1]["access_token"] == "cursor-access-refreshed"
    assert pool.settlements == ["release", "exchange:" + REFRESH_PLAIN, "success"]


async def test_serving_credential_rejection_without_refresh_settles_auth_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _FakeServingPool(_lease(refresh=None))
    fake = _FakeAgentRun([[CursorAgentError("unauthenticated", "rejected")]])
    await _open_serving(fake, monkeypatch, pool)
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await cursor_serving.open_cursor_source_stream(dict(_PLAIN_PAYLOAD))
    assert _error(excinfo.value)["code"] == "model_source_credentials_error"
    assert len(fake.calls) == 1
    assert pool.settlements == ["auth_rejected"]


async def test_serving_exchange_failure_settles_auth_rejected_and_answers_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _FakeServingPool(_lease())
    fake = _FakeAgentRun([[CursorAgentError("unauthenticated", "rejected")]])
    await _open_serving(fake, monkeypatch, pool, exchange_error=CursorClientError("transport_error", "down"))
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await cursor_serving.open_cursor_source_stream(dict(_PLAIN_PAYLOAD))
    assert _error(excinfo.value)["code"] == "model_source_credentials_error"
    assert len(fake.calls) == 1
    assert pool.settlements == ["release", "exchange:" + REFRESH_PLAIN, "auth_rejected"]


async def test_serving_second_rejection_settles_auth_rejected_without_another_exchange(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _FakeServingPool(_lease())
    fake = _FakeAgentRun(
        [
            [CursorAgentError("unauthenticated", "rejected")],
            [CursorAgentError("http_401", "still rejected")],
        ]
    )
    await _open_serving(fake, monkeypatch, pool)
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await cursor_serving.open_cursor_source_stream(dict(_PLAIN_PAYLOAD))
    assert _error(excinfo.value)["code"] == "model_source_credentials_error"
    assert len(fake.calls) == 2
    assert sum(1 for item in pool.settlements if item.startswith("exchange:")) == 1
    assert pool.settlements == ["release", "exchange:" + REFRESH_PLAIN, "auth_rejected"]


async def test_serving_rate_limit_maps_to_429_and_cools_the_account(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    fake = _FakeAgentRun([[CursorAgentError("resource_exhausted", "slow down")]])
    await _open_serving(fake, monkeypatch, pool)
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await cursor_serving.open_cursor_source_stream(dict(_PLAIN_PAYLOAD))
    assert excinfo.value.status_code == 429
    assert _error(excinfo.value)["code"] == "cursor_rate_limited"
    assert pool.settlements == ["failure:rate_limited"]


async def test_serving_client_departure_settles_release(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    fake = _success_run()
    await _open_serving(fake, monkeypatch, pool)
    stream = await cursor_serving.open_cursor_source_stream(dict(_PLAIN_PAYLOAD))
    body = cast(AsyncGenerator[bytes, None], stream.body)
    async for _chunk in body:
        break
    # The dispatch chain closes the body generators down to the wrapper; the
    # test mirrors that by closing the health wrapper explicitly.
    await body.aclose()
    await stream.aclose()
    assert pool.settlements == ["release"]


async def test_serving_transport_failure_is_transient(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    fake = _FakeAgentRun([[CursorAgentError("transport_error", "lost")]])
    await _open_serving(fake, monkeypatch, pool)
    with pytest.raises(ModelSourceForwardingError):
        await cursor_serving.open_cursor_source_stream(dict(_PLAIN_PAYLOAD))
    assert pool.settlements == ["failure:transient"]


async def test_serving_non_stream_completion_aggregates_the_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    fake = _success_run()
    await _open_serving(fake, monkeypatch, pool)
    result = await cursor_serving.open_cursor_source_completion(dict(_PLAIN_PAYLOAD))
    assert result.payload["status"] == "completed"
    assert result.payload["output_text"] == "hello world"
    assert result.upstream_status_code == 200
    assert result.usage is not None
    assert result.usage.input_tokens == 11
    assert result.usage.output_tokens == 7
    assert result.timings is None
    assert pool.settlements == ["success"]


async def test_serving_non_stream_truncation_fails_without_a_partial_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _FakeServingPool(_lease())
    fake = _FakeAgentRun([[_text("partial"), CursorAgentError("stream_truncated", "closed without a terminal")]])
    await _open_serving(fake, monkeypatch, pool)
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await cursor_serving.open_cursor_source_completion(dict(_PLAIN_PAYLOAD))
    assert _error(excinfo.value)["code"] == "invalid_upstream_response"
    assert pool.settlements == ["failure:transient"]


async def test_serving_missing_model_mapping_fails_closed_before_the_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _FakeServingPool(_lease())
    fake = _success_run()
    await _open_serving(fake, monkeypatch, pool)
    with pytest.raises(ModelSourceForwardingError) as excinfo:
        await cursor_serving.open_cursor_source_stream({"model": "  ", "input": "hi"})
    assert _error(excinfo.value)["code"] == "invalid_upstream_response"
    assert fake.calls == []
    assert pool.settlements == ["release"]


async def test_serving_forwards_the_stored_base_url_override(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _FakeServingPool(_lease())
    fake = _success_run()
    await _open_serving(fake, monkeypatch, pool)
    stream = await cursor_serving.open_cursor_source_stream(
        {**_PLAIN_PAYLOAD, "base_url": "https://cursor-mirror.unit.test"}
    )
    await _collect(stream.body)
    assert fake.calls[0]["base_url"] == "https://cursor-mirror.unit.test"
    assert pool.settlements == ["success"]
