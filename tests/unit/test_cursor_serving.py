import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from app.core.clients.cursor import CursorClientError
from app.core.clients.cursor_agent_v1.config import CursorAgentRunError
from app.core.clients.cursor_agent_v1.wire import decode_proto_fields
from app.core.clients.native_egress import NativeEgressHttp2Bidi
from app.core.types import JsonValue
from app.modules.account_providers.descriptors import CURSOR_PROVIDER
from app.modules.account_providers.repository import ProviderAccountCredentials
from app.modules.account_providers.serving import (
    ProviderServingPool,
    ServingFailureKind,
    ServingLease,
    ServingRoute,
    ServingSelection,
)
from app.modules.model_sources import cursor_serving
from app.modules.model_sources.cursor_ownership import CursorOwnershipError, CursorOwnershipIndex
from app.modules.model_sources.cursor_serving import collect_cursor_source_completion, open_cursor_source_stream
from app.modules.model_sources.forwarding import ModelSourceForwardingError


def _first_object(value: JsonValue) -> dict[str, JsonValue]:
    assert isinstance(value, list)
    assert isinstance(value[0], dict)
    return value[0]


def _error_code(error: ModelSourceForwardingError) -> JsonValue:
    detail = error.payload["error"]
    assert isinstance(detail, dict)
    return detail["code"]


def _varint(value: int) -> bytes:
    result = bytearray()
    while value >= 0x80:
        result.append((value & 0x7F) | 0x80)
        value >>= 7
    result.append(value)
    return bytes(result)


def _v(number: int, value: int) -> bytes:
    return _varint(number << 3) + _varint(value)


def _b(number: int, value: bytes) -> bytes:
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def _frame(payload: bytes, *, flags: int = 0) -> bytes:
    return bytes((flags,)) + len(payload).to_bytes(4, "big") + payload


def _text(text: str) -> bytes:
    return _frame(_b(1, _b(1, _b(1, text.encode()))))


def _turn_end() -> bytes:
    return _frame(_b(1, _b(14, _v(1, 10) + _v(2, 4))))


def _end() -> bytes:
    return _frame(b"", flags=2)


def _mcp() -> bytes:
    args = _b(3, b"call-1") + _b(5, b"lookup")
    return _frame(_b(2, _v(1, 9) + _b(15, b"exec-1") + _b(11, args)))


def _kv_get(root_id: bytes) -> bytes:
    return _frame(_b(4, _v(1, 4) + _b(2, _b(1, root_id))))


def _history_roots(run_frame: bytes) -> list[bytes]:
    _, _, agent = decode_proto_fields(run_frame[5:])[0]
    assert isinstance(agent, bytes)
    state = next(value for number, _, value in decode_proto_fields(agent) if number == 1)
    assert isinstance(state, bytes)
    return [value for number, _, value in decode_proto_fields(state) if number == 1 and isinstance(value, bytes)]


class _Stream(NativeEgressHttp2Bidi):
    def __init__(self) -> None:
        self.status = 200
        self.sent: list[bytes] = []
        self.queue: asyncio.Queue[object] = asyncio.Queue()
        self.closed = False
        self.open_calls = 0

    async def send_bytes(self, data: bytes) -> None:
        if self.closed:
            raise RuntimeError("closed")
        self.sent.append(data)

    async def iter_bytes(self):
        while True:
            item = await self.queue.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            yield item

    async def aclose(self) -> None:
        if not self.closed:
            self.closed = True
            self.queue.put_nowait(None)

    def emit(self, *items: object) -> None:
        for item in items:
            self.queue.put_nowait(item)
        if any(isinstance(item, bytes) and len(item) >= 5 and item[:1] == b"\x02" for item in items):
            self.queue.put_nowait(None)


class _Pool(ProviderServingPool):
    def __init__(self, *, available: bool = True, current: bool = True) -> None:
        self.available = available
        self.current = current
        self.lease = ServingLease(
            provider_key="cursor",
            account_key="account",
            credentials=ProviderAccountCredentials("test-token", None, None),
            expected_access_token_encrypted=b"generation",
            expected_last_refresh=datetime(2026, 1, 1, tzinfo=UTC),
            route=ServingRoute("account-ref", "rotation"),
            _claim=object(),
        )
        self.acquire_calls = 0
        self.selection: ServingSelection | None = None
        self.successes = 0
        self.releases = 0
        self.auth_rejections = 0
        self.failures: list[ServingFailureKind] = []

    async def acquire(self, provider, *, selection: ServingSelection = ServingSelection()):
        self.acquire_calls += 1
        self.selection = selection
        assert provider.key == CURSOR_PROVIDER.key
        return self.lease if self.available else None

    async def lease_is_current(self, lease) -> bool:
        return self.current

    def report_success(self, lease) -> None:
        self.successes += 1

    def release(self, lease) -> None:
        self.releases += 1

    async def report_auth_rejected(self, lease) -> bool:
        self.auth_rejections += 1
        return True

    def report_failure(self, lease, kind: ServingFailureKind, *, retry_after_seconds: int | None = None) -> timedelta:
        assert retry_after_seconds is None
        self.failures.append(kind)
        return timedelta()


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        return None


async def _route(*args, **kwargs):
    return None


def _payload(text: str = "hello") -> dict:
    return {"input": text, "tools": [{"type": "function", "name": "lookup", "parameters": {"type": "object"}}]}


async def _open(
    monkeypatch: pytest.MonkeyPatch,
    pool: _Pool,
    stream: _Stream,
    payload: dict | None = None,
    model: str = "cursor/public",
    ownership: CursorOwnershipIndex | None = None,
    resolver=_route,
    assigned_source_ids: set[str] | None = {"source"},
    assigned_account_ids: set[str] | None = {"account"},
    allowed_models: set[str] | None = None,
    enforced_model: str | None = None,
):
    monkeypatch.setattr(cursor_serving, "SessionLocal", _Session)
    routes = []

    async def opener(token: str, **open_kwargs):
        assert token == "test-token"
        stream.open_calls += 1
        routes.append(open_kwargs)
        await stream.send_bytes(open_kwargs["body"])
        return stream

    result = await open_cursor_source_stream(
        payload or _payload(),
        public_model=model,
        upstream_model="upstream",
        source_id="source",
        api_key_id="key",
        pool=pool,
        ownership=ownership or CursorOwnershipIndex(),
        agent_opener=opener,
        route_resolver=resolver,
        assigned_source_ids=assigned_source_ids,
        assigned_account_ids=assigned_account_ids,
        allowed_models=allowed_models if allowed_models is not None else {model},
        enforced_model=enforced_model,
    )
    return result, routes


async def _wait_initial(stream: _Stream) -> None:
    for _ in range(100):
        if stream.sent:
            return
        await asyncio.sleep(0)
    raise AssertionError("initial Run was not sent")


async def test_text_completion_uses_cursor_lease_and_settles_success(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    stream, routes = await _open(monkeypatch, pool, native)
    completion = asyncio.create_task(collect_cursor_source_completion(stream))
    await _wait_initial(native)
    native.emit(_text("answer"), _turn_end(), _end())
    result = await asyncio.wait_for(completion, 1)
    assert result.payload["model"] == "cursor/public"
    assert _first_object(_first_object(result.payload["output"])["content"])["text"] == "answer"
    assert result.usage is not None and result.usage.output_tokens == 4
    assert pool.selection is not None and pool.selection.exclusive
    assert pool.selection.upstream_model == "upstream" and pool.selection.allowed_account_keys == {"account"}
    assert pool.successes == 1
    assert routes[0]["allow_direct_egress"]
    assert native.sent == [routes[0]["body"]]
    assert _history_roots(native.sent[0]) == []


async def test_cursor_invalidated_after_open_cannot_repeat_run(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    ownership = CursorOwnershipIndex()
    stream, routes = await _open(monkeypatch, pool, native, ownership=ownership)
    assert len(ownership._claims) == 1 and native.sent == [routes[0]["body"]]
    ownership.clear()
    with pytest.raises(ModelSourceForwardingError, match="ownership changed"):
        await collect_cursor_source_completion(stream)
    assert native.closed and len(native.sent) == 1
    assert pool.releases == 1 and not pool.failures


async def test_function_call_parks_account_and_next_request_reads_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    first_native = _Stream()
    first, _ = await _open(monkeypatch, pool, first_native)
    completion = asyncio.create_task(collect_cursor_source_completion(first))
    await _wait_initial(first_native)
    first_native.emit(_mcp())
    result = await asyncio.wait_for(completion, 1)
    assert _first_object(result.payload["output"])["type"] == "function_call"
    assert _first_object(result.payload["output"])["call_id"] == "call-1"
    assert first_native.closed
    assert pool.successes == 1

    second_native = _Stream()
    history_payload = {
        "input": [
            {"role": "user", "content": "run"},
            {"type": "function_call", "call_id": "call-1", "name": "lookup", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "call-1", "output": "unique-result-marker"},
            {"role": "user", "content": "use it"},
        ]
    }
    second, _ = await _open(monkeypatch, pool, second_native, history_payload)
    completion = asyncio.create_task(collect_cursor_source_completion(second))
    await _wait_initial(second_native)
    for root_id in _history_roots(second_native.sent[0]):
        second_native.emit(_kv_get(root_id))
    for _ in range(100):
        if any(b"unique-result-marker" in sent for sent in second_native.sent):
            break
        await asyncio.sleep(0)
    assert any(b"unique-result-marker" in sent for sent in second_native.sent)
    second_native.emit(_text("used"), _turn_end(), _end())
    result = await asyncio.wait_for(completion, 1)
    assert _first_object(_first_object(result.payload["output"])["content"])["text"] == "used"


async def test_invalid_payload_is_rejected_before_account_acquire(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    with pytest.raises(Exception, match="nonempty user turn"):
        await _open(monkeypatch, pool, _Stream(), {"input": ""})
    assert pool.acquire_calls == 0


async def test_unavailable_and_changed_accounts_have_fixed_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ModelSourceForwardingError, match="No eligible Cursor") as error:
        await _open(monkeypatch, _Pool(available=False), _Stream())
    assert error.value.status_code == 503
    assert _error_code(error.value) == "cursor_no_active_account"

    pool = _Pool(current=False)
    with pytest.raises(ModelSourceForwardingError, match="access changed") as error:
        await _open(monkeypatch, pool, _Stream())
    assert _error_code(error.value) == "cursor_account_changed"
    assert pool.releases == 1


async def test_open_auth_rejection_settles_reauth(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    monkeypatch.setattr(cursor_serving, "SessionLocal", _Session)
    ownership = CursorOwnershipIndex()

    async def opener(*args, **kwargs):
        assert len(ownership._claims) == 1 and kwargs["body"]
        raise CursorClientError("unauthenticated", "upstream text with a credential", 401)

    with pytest.raises(ModelSourceForwardingError, match="credentials cannot be used") as error:
        await open_cursor_source_stream(
            _payload(),
            public_model="cursor/public",
            upstream_model="upstream",
            source_id="source",
            api_key_id="key",
            assigned_source_ids={"source"},
            assigned_account_ids=None,
            allowed_models=None,
            enforced_model=None,
            pool=pool,
            ownership=ownership,
            agent_opener=opener,
            route_resolver=_route,
        )
    assert _error_code(error.value) == "model_source_credentials_error"
    assert not ownership._active and not ownership._claims
    assert pool.auth_rejections == 1


async def test_midstream_failure_is_sanitized_and_marks_transient(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    stream, _ = await _open(monkeypatch, pool, native)
    completion = asyncio.create_task(collect_cursor_source_completion(stream))
    await _wait_initial(native)
    native.emit(RuntimeError("credential-in-upstream-error"))
    with pytest.raises(ModelSourceForwardingError, match="transport failed") as error:
        await asyncio.wait_for(completion, 1)
    assert "credential-in-upstream-error" not in str(error.value)
    assert _error_code(error.value) == "model_source_unreachable"
    assert pool.failures == [ServingFailureKind.TRANSIENT]


@pytest.mark.parametrize(
    "overrides",
    [
        {"assigned_source_ids": None},
        {"assigned_source_ids": set()},
        {"assigned_source_ids": {"different"}},
        {"allowed_models": {"different"}},
        {"enforced_model": "different"},
        {"assigned_account_ids": set()},
    ],
)
async def test_source_and_model_policy_is_enforced_before_acquire(
    monkeypatch: pytest.MonkeyPatch, overrides: dict
) -> None:
    pool = _Pool()
    native = _Stream()
    with pytest.raises(ModelSourceForwardingError, match="cannot use") as error:
        await _open(monkeypatch, pool, native, **overrides)
    assert error.value.status_code == 403
    assert pool.acquire_calls == 0
    assert native.open_calls == 0


async def test_account_policy_rejects_selected_lease_before_opener(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    with pytest.raises(ModelSourceForwardingError, match="selected Cursor account") as error:
        await _open(monkeypatch, pool, native, assigned_account_ids={"different"})
    assert error.value.status_code == 403
    assert pool.acquire_calls == 1
    assert pool.releases == 1
    assert native.open_calls == 0


async def test_never_started_cleanup_failure_does_not_release_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingCloseStream(_Stream):
        async def aclose(self) -> None:
            raise RuntimeError("close-secret")

    pool = _Pool()
    native = FailingCloseStream()
    stream, _ = await _open(monkeypatch, pool, native)
    with pytest.raises(Exception, match="invalid or incomplete response"):
        await stream.aclose()
    assert pool.releases == 0
    assert pool.successes == 0


async def test_opener_cleanup_finishes_before_health_settlement(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    cleanup = asyncio.Event()

    async def wait_cleanup() -> None:
        await cleanup.wait()

    cleanup_task = asyncio.create_task(wait_cleanup())
    monkeypatch.setattr(cursor_serving, "SessionLocal", _Session)

    async def opener(*args, **kwargs):
        raise CursorAgentRunError("unauthenticated", "fixed", 401, native, cleanup_task)

    opening = asyncio.create_task(
        open_cursor_source_stream(
            _payload(),
            public_model="cursor/public",
            upstream_model="upstream",
            source_id="source",
            api_key_id="key",
            assigned_source_ids={"source"},
            assigned_account_ids=None,
            allowed_models=None,
            enforced_model=None,
            pool=pool,
            ownership=CursorOwnershipIndex(),
            agent_opener=opener,
            route_resolver=_route,
        )
    )
    await asyncio.sleep(0)
    assert not opening.done()
    assert pool.auth_rejections == 0
    cleanup.set()
    with pytest.raises(Exception, match="credentials cannot be used"):
        await asyncio.wait_for(opening, 1)
    assert pool.auth_rejections == 1


async def test_ownership_start_failure_settles_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    class ExhaustedOwnership(CursorOwnershipIndex):
        def start(self, scope):
            raise CursorOwnershipError("capacity")

    pool = _Pool()
    with pytest.raises(Exception, match="ownership changed"):
        await _open(monkeypatch, pool, _Stream(), ownership=ExhaustedOwnership())
    assert pool.releases == 1


async def test_projector_validation_failure_happens_before_acquire(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    with pytest.raises(Exception, match="model identifier"):
        await _open(monkeypatch, pool, _Stream(), model="x" * 1025)
    assert pool.acquire_calls == 0


async def test_cleanup_failure_preserves_primary_protocol_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingCloseStream(_Stream):
        async def aclose(self) -> None:
            raise RuntimeError("close-secret")

    pool = _Pool()
    native = FailingCloseStream()
    stream, _ = await _open(monkeypatch, pool, native)
    completion = asyncio.create_task(collect_cursor_source_completion(stream))
    await _wait_initial(native)
    native.emit(_end())
    with pytest.raises(ModelSourceForwardingError, match="invalid or incomplete response") as error:
        await asyncio.wait_for(completion, 1)
    assert _error_code(error.value) == "model_source_response_invalid"
    assert pool.releases == 0


async def test_concurrent_stream_close_does_not_leak_generator_runtime_error(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    stream, _ = await _open(monkeypatch, pool, native)
    body = stream.body
    following = asyncio.create_task(anext(body))
    await _wait_initial(native)
    closing = asyncio.create_task(stream.aclose())
    await asyncio.wait_for(closing, 1)
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(following, 1)
    assert pool.releases == 1


async def test_buffered_terminal_refusal_wins_over_park(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    stream, _ = await _open(monkeypatch, pool, native)
    completion = asyncio.create_task(collect_cursor_source_completion(stream))
    await _wait_initial(native)
    refusal = json.dumps({"error": {"code": "permission_denied", "message": "secret"}}).encode()
    native.emit(_mcp() + _frame(refusal, flags=2))
    with pytest.raises(Exception, match="credentials cannot be used"):
        await asyncio.wait_for(completion, 1)
    assert pool.successes == 0
    assert pool.auth_rejections == 1


async def test_route_failure_is_neutral_for_account_health(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()

    async def failing_route(*args, **kwargs):
        raise RuntimeError("route-secret")

    monkeypatch.setattr(cursor_serving, "SessionLocal", _Session)
    with pytest.raises(Exception, match="failed before a complete response"):
        await open_cursor_source_stream(
            _payload(),
            public_model="cursor/public",
            upstream_model="upstream",
            source_id="source",
            api_key_id="key",
            assigned_source_ids={"source"},
            assigned_account_ids=None,
            allowed_models=None,
            enforced_model=None,
            pool=pool,
            ownership=CursorOwnershipIndex(),
            agent_opener=AsyncMock(return_value=native),
            route_resolver=failing_route,
        )
    assert pool.releases == 1
    assert not pool.failures
    assert native.open_calls == 0


async def test_close_while_consumer_is_paused_settles_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    stream, _ = await _open(monkeypatch, pool, native)
    body = stream.body
    following = asyncio.create_task(anext(body))
    await _wait_initial(native)
    native.emit(_text("first"))
    await asyncio.wait_for(following, 1)
    await stream.aclose()
    assert pool.releases == 1


async def test_close_can_retry_after_transient_cleanup_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    class FlakyCloseStream(_Stream):
        def __init__(self) -> None:
            super().__init__()
            self.close_calls = 0

        async def aclose(self) -> None:
            self.close_calls += 1
            if self.close_calls == 1:
                raise RuntimeError("temporary-close-failure")
            await super().aclose()

    pool = _Pool()
    ownership = CursorOwnershipIndex()
    native = FlakyCloseStream()
    stream, _ = await _open(monkeypatch, pool, native, ownership=ownership)
    with pytest.raises(Exception, match="invalid or incomplete response"):
        await stream.aclose()
    assert len(ownership._claims) == 1
    await stream.aclose()
    assert not ownership._active and not ownership._claims
    assert native.close_calls == 2
    assert pool.releases == 1


async def test_stale_ownership_abort_does_not_mask_route_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    ownership = CursorOwnershipIndex()

    async def failing_route(*args, **kwargs):
        ownership.clear()
        raise RuntimeError("route-secret")

    with pytest.raises(Exception, match="failed before a complete response"):
        await _open(monkeypatch, pool, _Stream(), ownership=ownership, resolver=failing_route)
    assert pool.releases == 1


async def test_cleanup_failure_preserves_original_cursor_error(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()

    async def failed_cleanup() -> None:
        raise RuntimeError("cleanup-secret")

    cleanup_task = asyncio.create_task(failed_cleanup())
    monkeypatch.setattr(cursor_serving, "SessionLocal", _Session)

    async def opener(*args, **kwargs):
        raise CursorAgentRunError("unauthenticated", "fixed", 401, native, cleanup_task)

    with pytest.raises(ModelSourceForwardingError, match="credentials cannot be used") as error:
        await open_cursor_source_stream(
            _payload(),
            public_model="cursor/public",
            upstream_model="upstream",
            source_id="source",
            api_key_id="key",
            assigned_source_ids={"source"},
            assigned_account_ids=None,
            allowed_models=None,
            enforced_model=None,
            pool=pool,
            ownership=CursorOwnershipIndex(),
            agent_opener=opener,
            route_resolver=_route,
        )
    assert _error_code(error.value) == "model_source_credentials_error"
    assert pool.auth_rejections == 0


async def test_refusal_in_next_chunk_also_wins_over_park(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    stream, _ = await _open(monkeypatch, pool, native)
    completion = asyncio.create_task(collect_cursor_source_completion(stream))
    await _wait_initial(native)
    refusal = json.dumps({"error": {"code": "permission_denied", "message": "secret"}}).encode()
    native.emit(_mcp())
    native.emit(_frame(refusal, flags=2))
    with pytest.raises(Exception, match="credentials cannot be used"):
        await asyncio.wait_for(completion, 1)
    assert pool.successes == 0
    assert pool.auth_rejections == 1


async def test_fragmented_refusal_in_ready_chunks_wins_over_park(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    stream, _ = await _open(monkeypatch, pool, native)
    completion = asyncio.create_task(collect_cursor_source_completion(stream))
    await _wait_initial(native)
    refusal = _frame(json.dumps({"error": {"code": "permission_denied", "message": "secret"}}).encode(), flags=2)
    native.emit(_mcp())
    native.emit(refusal[:3])
    native.emit(refusal[3:])
    with pytest.raises(Exception, match="credentials cannot be used"):
        await asyncio.wait_for(completion, 1)
    assert pool.successes == 0
    assert pool.auth_rejections == 1


async def test_concurrent_close_preserves_auth_health_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    class ControlledCloseStream(_Stream):
        def __init__(self) -> None:
            super().__init__()
            self.close_started = asyncio.Event()
            self.release_close = asyncio.Event()

        async def aclose(self) -> None:
            self.close_started.set()
            await self.release_close.wait()
            await super().aclose()

    pool = _Pool()
    native = ControlledCloseStream()
    stream, _ = await _open(monkeypatch, pool, native)
    completion = asyncio.create_task(collect_cursor_source_completion(stream))
    await _wait_initial(native)
    refusal = _frame(json.dumps({"error": {"code": "permission_denied", "message": "secret"}}).encode(), flags=2)
    native.emit(refusal)
    await asyncio.wait_for(native.close_started.wait(), 1)
    closing = asyncio.create_task(stream.aclose())
    await asyncio.sleep(0)
    native.release_close.set()
    await asyncio.wait_for(closing, 1)
    with pytest.raises(Exception, match="credentials cannot be used"):
        await asyncio.wait_for(completion, 1)
    assert pool.auth_rejections == 1
    assert pool.releases == 0


async def test_refusal_is_checked_before_function_call_publication(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    stream, _ = await _open(monkeypatch, pool, native)
    refusal = _frame(json.dumps({"error": {"code": "permission_denied", "message": "secret"}}).encode(), flags=2)
    native.emit(_mcp())
    native.emit(refusal[:3])
    native.emit(refusal[3:])
    frames = []
    with pytest.raises(Exception, match="credentials cannot be used"):
        async for frame in stream.body:
            frames.append(frame)
    assert not any(b"response.output_item.added" in frame and b"function_call" in frame for frame in frames)
    assert pool.auth_rejections == 1


async def test_clean_terminal_in_sixty_fourth_chunk_completes_park(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    stream, _ = await _open(monkeypatch, pool, native)
    completion = asyncio.create_task(collect_cursor_source_completion(stream))
    await _wait_initial(native)
    native.emit(_mcp())
    heartbeat = _frame(_b(1, _b(13, b"")))
    for _ in range(63):
        native.emit(heartbeat)
    native.emit(_turn_end() + _end())
    result = await asyncio.wait_for(completion, 1)
    assert _first_object(result.payload["output"])["type"] == "function_call"
    assert pool.successes == 1


async def test_post_terminal_data_in_next_chunk_is_rejected_before_park_publication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = _Pool()
    native = _Stream()
    stream, _ = await _open(monkeypatch, pool, native)
    completion = asyncio.create_task(collect_cursor_source_completion(stream))
    await _wait_initial(native)
    native.emit(_mcp())
    native.emit(_turn_end() + _end())
    native.emit(_text("late"))
    with pytest.raises(Exception, match="invalid or incomplete response"):
        await asyncio.wait_for(completion, 1)
    assert pool.successes == 0


async def test_exec_abort_after_mcp_is_rejected_before_park_publication(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    stream, _ = await _open(monkeypatch, pool, native)
    completion = asyncio.create_task(collect_cursor_source_completion(stream))
    await _wait_initial(native)
    native.emit(_mcp())
    native.emit(_frame(_b(5, b"")))
    with pytest.raises(Exception, match="invalid or incomplete response"):
        await asyncio.wait_for(completion, 1)
    assert pool.successes == 0


async def test_park_preserves_turn_usage_for_settlement(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = _Pool()
    native = _Stream()
    stream, _ = await _open(monkeypatch, pool, native)
    completion = asyncio.create_task(collect_cursor_source_completion(stream))
    await _wait_initial(native)
    native.emit(_frame(_b(1, _b(8, _v(1, 4)))), _mcp(), _turn_end(), _end())
    result = await asyncio.wait_for(completion, 1)
    assert result.usage is not None
    assert result.usage.input_tokens == 10
    assert result.usage.output_tokens == 4
    assert pool.successes == 1
