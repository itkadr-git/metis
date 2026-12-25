import asyncio
import hashlib
from collections.abc import AsyncIterator, Iterable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from app.core.clients.cursor_agent_v1.connect import ConnectProtocolError, frame_connect
from app.core.clients.cursor_agent_v1.wire import (
    CursorRunRequest,
    CursorToolDefinition,
    CursorToolResult,
    decode_proto_fields,
)
from app.core.clock import RealScheduler
from app.modules.account_providers.serving import ServingOwner
from app.modules.model_sources.cursor_ownership import (
    CursorConversationScope,
    CursorOwnershipError,
    CursorOwnershipIndex,
    cursor_access_scope,
)
from app.modules.model_sources.cursor_runner import CursorAgentRunner, CursorRunnerError, CursorRunnerEvent

_TOOL = CursorToolDefinition("lookup", "Lookup a value", '{"type":"object"}')


def _varint(value: int) -> bytes:
    encoded = bytearray()
    while value >= 0x80:
        encoded.append((value & 0x7F) | 0x80)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def _v(number: int, value: int) -> bytes:
    return _varint(number << 3) + _varint(value)


def _b(number: int, value: bytes) -> bytes:
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def _interaction(number: int, update: bytes = b"") -> bytes:
    return frame_connect(_b(1, _b(number, update)))


def _exec(number: int, args: bytes, *, numeric_id: int = 9, exec_id: str = "exec-1") -> bytes:
    return frame_connect(_b(2, _v(1, numeric_id) + _b(15, exec_id.encode()) + _b(number, args)))


def _kv(number: int, args: bytes, *, numeric_id: int = 4) -> bytes:
    return frame_connect(_b(4, _v(1, numeric_id) + _b(number, args)))


def _mcp(call_id: str = "call-1", arguments: bytes = b"") -> bytes:
    return _exec(11, _b(3, call_id.encode()) + _b(5, b"lookup") + arguments)


def _turn_end() -> bytes:
    return _interaction(14, _v(1, 11) + _v(2, 7) + _v(3, 5) + _v(4, 2) + _v(5, 3))


def _end() -> bytes:
    return frame_connect(b"", flags=2)


async def _next_event(events: AsyncIterator[CursorRunnerEvent]) -> CursorRunnerEvent:
    return await anext(events)


def _outer(payload: bytes) -> tuple[int, bytes]:
    fields = decode_proto_fields(payload[5:])
    assert len(fields) == 1
    number, kind, value = fields[0]
    assert kind == 2 and isinstance(value, bytes)
    return number, value


class _Stream:
    def __init__(self, *, auto_eof: bool = True) -> None:
        self.status = 200
        self.sent: list[bytes] = []
        self.closed = False
        self.auto_eof = auto_eof
        self.queue: asyncio.Queue[Any] = asyncio.Queue()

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

    def emit(self, *chunks: bytes | BaseException | None) -> None:
        for chunk in chunks:
            self.queue.put_nowait(chunk)
        if self.auto_eof and any(isinstance(chunk, bytes) and chunk[:1] == b"\x02" for chunk in chunks):
            self.queue.put_nowait(None)


def _scope(index: CursorOwnershipIndex, name: str = "key"):
    owner = ServingOwner("cursor", name, datetime(2026, 1, 1, tzinfo=UTC), b"generation")
    scope = CursorConversationScope(
        access_hash=cursor_access_scope(
            api_key_id=name,
            assigned_source_ids={"source"},
            assigned_account_ids={"account"},
            allowed_models={"cursor/model"},
            enforced_model=None,
            source_id="source",
            public_model="cursor/model",
            upstream_model="upstream-model",
            client_session="session",
        ),
        source_id="source",
        public_model="cursor/model",
        upstream_model="upstream-model",
        owner=owner,
    )
    return index.start(scope)


def _request(index: CursorOwnershipIndex, turn, text: str = "continue") -> CursorRunRequest:
    return CursorRunRequest(
        model="upstream-model",
        conversation_id=index._items[turn.handle].upstream_uuid,
        user_text=text,
        tools=(_TOOL,),
        system_text="instructions",
    )


def _runner(*, heartbeat: float = 60.0):
    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = _Stream()
    request = _request(index, turn)
    runner = CursorAgentRunner(stream, request, turn, index, heartbeat_interval_seconds=heartbeat)
    return runner, stream, index, turn, request


async def _started(runner: CursorAgentRunner, stream: _Stream):
    events = runner.events()
    pending = asyncio.create_task(_next_event(events))
    for _ in range(100):
        if stream.sent:
            break
        await asyncio.sleep(0)
    assert stream.sent
    return events, pending


async def _finish_text(stream: _Stream, events, text: str = "answer"):
    stream.emit(_interaction(1, _b(1, text.encode())), _turn_end(), _end())
    assert (await anext(events)).kind == "text"
    assert (await anext(events)).kind == "turn_ended"
    assert (await anext(events)).kind == "done"
    with pytest.raises(StopAsyncIteration):
        await anext(events)


async def test_function_call_result_round_trip_preserves_identity() -> None:
    runner, stream, index, turn, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_mcp(arguments=_b(2, _b(1, b"key") + _b(2, _b(3, b"value")))))
    event = await asyncio.wait_for(pending, 1)
    assert event.kind == "function_call"
    assert event.call is not None
    assert event.call.call_id == "call-1"
    assert event.call.arguments_json == '{"key":"value"}'

    result = CursorToolResult("call-1", "unique-result-marker")
    runner.submit_tool_result(result)
    accepted = await asyncio.wait_for(anext(events), 1)
    assert accepted.kind == "tool_result_accepted"
    number, exec_message = _outer(stream.sent[-1])
    assert number == 2
    fields = {number: value for number, _, value in decode_proto_fields(exec_message)}
    assert fields[1] == 9
    assert fields[15] == b"exec-1"
    assert isinstance(fields[11], bytes)
    assert b"unique-result-marker" in fields[11]

    await _finish_text(stream, events)
    next_turn = index.continue_turn(turn)
    assert next_turn.generation == 2
    with pytest.raises(CursorOwnershipError, match="duplicated or late"):
        runner.submit_tool_result(result)


async def test_duplicate_call_is_rejected_before_second_execution() -> None:
    runner, stream, _, _, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    executions = 1
    stream.emit(_mcp())
    with pytest.raises(CursorOwnershipError, match="pending or completed"):
        await asyncio.wait_for(anext(events), 1)
    assert executions == 1
    assert stream.closed


async def test_foreign_early_and_duplicate_results_never_reach_upstream() -> None:
    runner, stream, _, _, _ = _runner()
    with pytest.raises(CursorOwnershipError, match="foreign, duplicated or late"):
        runner.submit_tool_result(CursorToolResult("foreign", "no"))
    events, pending = await _started(runner, stream)
    stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    with pytest.raises(CursorOwnershipError, match="foreign, duplicated or late"):
        runner.submit_tool_result(CursorToolResult("foreign", "no"))
    result = CursorToolResult("call-1", "yes")
    runner.submit_tool_result(result)
    with pytest.raises(CursorOwnershipError, match="foreign, duplicated or late"):
        runner.submit_tool_result(result)
    assert (await anext(events)).kind == "tool_result_accepted"
    with pytest.raises(CursorOwnershipError, match="foreign, duplicated or late"):
        runner.submit_tool_result(result)
    assert sum(_outer(payload)[0] == 2 for payload in stream.sent) == 1
    await runner.aclose()


async def test_cancel_invalidates_old_generation_and_late_result() -> None:
    runner, stream, index, turn, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    result = CursorToolResult("call-1", "late")
    await runner.aclose()
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(anext(events), 1)
    next_turn = index.continue_turn(turn)
    assert next_turn.generation == 2
    with pytest.raises(CursorOwnershipError, match="foreign, duplicated or late"):
        runner.submit_tool_result(result)
    assert not index.is_current(turn)


async def test_cross_account_conversation_and_model_are_refused_before_network() -> None:
    index = CursorOwnershipIndex()
    first = _scope(index, "first")
    second = _scope(index, "second")
    first_request = _request(index, first, "same text")
    second_request = _request(index, second, "same text")
    stream = _Stream()
    runner = CursorAgentRunner(stream, second_request, first, index)
    with pytest.raises(CursorOwnershipError, match="foreign to its conversation owner"):
        await anext(runner.events())
    assert not stream.sent

    wrong_model = CursorRunRequest(
        model="other-model",
        conversation_id=first_request.conversation_id,
        user_text="same text",
        tools=(_TOOL,),
    )
    runner = CursorAgentRunner(_Stream(), wrong_model, first, index)
    with pytest.raises(CursorOwnershipError, match="foreign to its conversation owner"):
        await anext(runner.events())
    assert second_request.conversation_id != first_request.conversation_id


async def test_three_turns_reuse_only_their_own_conversation() -> None:
    index = CursorOwnershipIndex()
    turn = _scope(index)
    for generation in range(1, 4):
        stream = _Stream()
        request = _request(index, turn, f"turn-{generation}")
        runner = CursorAgentRunner(stream, request, turn, index)
        events, pending = await _started(runner, stream)
        stream.emit(_turn_end(), _end())
        assert (await pending).kind == "turn_ended"
        assert (await anext(events)).kind == "done"
        if generation < 3:
            turn = index.continue_turn(turn)
    assert turn.generation == 3


async def test_request_context_kv_checkpoint_and_usage() -> None:
    runner, stream, _, _, _ = _runner()
    events, pending = await _started(runner, stream)
    blob = b'{"role":"user","content":"saved"}'
    blob_id = hashlib.sha256(blob).digest()
    stream.emit(
        _exec(10, b"", numeric_id=7),
        _kv(3, _b(1, blob_id) + _b(2, blob)),
        _kv(2, _b(1, blob_id)),
        frame_connect(_b(3, b"checkpoint")),
        _interaction(8, _v(1, 7)),
        _turn_end(),
        _end(),
    )
    checkpoint = await asyncio.wait_for(pending, 1)
    assert checkpoint.kind == "checkpoint"
    assert checkpoint.blobs is not None and checkpoint.blobs[blob_id.hex()] == blob
    usage = await anext(events)
    assert usage.usage is not None and usage.usage.token_delta == 7
    terminal = await anext(events)
    assert terminal.usage is not None
    assert terminal.usage.input_tokens == 11
    assert terminal.usage.output_tokens == 7
    assert terminal.usage.cached_input_tokens == 5
    assert (await anext(events)).kind == "done"
    assert any(_outer(payload)[0] == 2 for payload in stream.sent)
    assert sum(_outer(payload)[0] == 3 for payload in stream.sent) == 2


async def test_heartbeat_continues_while_tool_is_executing() -> None:
    runner, stream, _, _, _ = _runner(heartbeat=0.01)
    events, pending = await _started(runner, stream)
    stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    following = asyncio.create_task(_next_event(events))
    await asyncio.sleep(0.035)
    assert any(_outer(payload)[0] == 7 for payload in stream.sent)
    await runner.aclose()
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(following, 1)


async def test_transcript_tool_completion_does_not_dispatch() -> None:
    runner, stream, _, _, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_interaction(3, _b(1, b"call-1")), _interaction(1, _b(1, b"done")), _turn_end(), _end())
    assert (await pending).kind == "text"
    assert (await anext(events)).kind == "turn_ended"
    assert (await anext(events)).kind == "done"


async def test_terminal_with_pending_call_fails_closed() -> None:
    runner, stream, index, turn, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    stream.emit(_turn_end(), _end())
    assert (await anext(events)).kind == "turn_ended"
    with pytest.raises(CursorRunnerError, match="pending tool calls"):
        await asyncio.wait_for(anext(events), 1)
    assert index.continue_turn(turn).generation == 2


async def test_connection_loss_requires_terminal_and_releases_turn() -> None:
    runner, stream, index, turn, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(None)
    with pytest.raises(ConnectProtocolError, match="before a complete EndStream"):
        await asyncio.wait_for(pending, 1)
    assert index.continue_turn(turn).generation == 2


async def test_unsupported_exec_and_invalid_arguments_fail_without_secrets() -> None:
    runner, stream, _, _, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_exec(2, _b(1, b"secret-command")))
    with pytest.raises(CursorRunnerError, match="unsupported operation") as error:
        await asyncio.wait_for(pending, 1)
    assert "secret-command" not in str(error.value)

    runner, stream, _, _, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_mcp(arguments=_b(2, _b(1, b"key") + _b(2, _b(2, b"\x00" * 8)))))
    with pytest.raises(CursorRunnerError):
        await asyncio.wait_for(pending, 1)


async def test_history_added_during_encoding_counts_toward_blob_bound() -> None:
    index = CursorOwnershipIndex()
    turn = _scope(index)
    request = replace(
        _request(index, turn),
        history_messages=(b'{"role":"user","content":"history exceeds the small test bound"}',),
    )
    stream = _Stream()
    runner = CursorAgentRunner(stream, request, turn, index, max_blob_bytes=8)
    with pytest.raises(CursorRunnerError, match="blob store exceeds"):
        await anext(runner.events())
    assert not stream.sent
    assert index.continue_turn(turn).generation == 2


async def test_pending_numeric_exec_id_cannot_be_reused() -> None:
    runner, stream, _, _, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    stream.emit(_mcp("call-2"))
    with pytest.raises(CursorRunnerError, match="numeric exec ID"):
        await asyncio.wait_for(anext(events), 1)


async def test_close_timeout_is_bounded_and_aborts_generation() -> None:
    class HangingCloseStream(_Stream):
        async def aclose(self) -> None:
            await asyncio.Event().wait()

    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = HangingCloseStream()
    runner = CursorAgentRunner(
        stream,
        _request(index, turn),
        turn,
        index,
        close_timeout_seconds=0.01,
    )
    with pytest.raises(CursorRunnerError, match="cleanup failed"):
        await asyncio.wait_for(runner.aclose(), 0.1)
    assert index.continue_turn(turn).generation == 2


async def test_duplicate_runner_cannot_claim_or_abort_active_turn() -> None:
    runner, stream, index, turn, request = _runner()
    events, pending = await _started(runner, stream)

    duplicate = CursorAgentRunner(_Stream(), request, turn, index)
    with pytest.raises(CursorOwnershipError, match="already active"):
        await anext(duplicate.events())
    assert index.claim_is_current(turn, runner._claim)

    wrong_model = replace(request, model="other-model")
    rejected = CursorAgentRunner(_Stream(), wrong_model, turn, index)
    with pytest.raises(CursorOwnershipError, match="foreign to its conversation owner"):
        await anext(rejected.events())
    assert index.claim_is_current(turn, runner._claim)

    stream.emit(_turn_end(), _end())
    assert (await pending).kind == "turn_ended"
    assert (await anext(events)).kind == "done"
    assert index.continue_turn(turn).generation == 2


async def test_stale_generation_result_is_rejected_at_submission() -> None:
    runner, stream, index, turn, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    index.abort(turn, claim=runner._claim)
    next_turn = index.continue_turn(turn)
    with pytest.raises(CursorOwnershipError, match="foreign, duplicated or late"):
        runner.submit_tool_result(CursorToolResult("call-1", "stale"))
    await runner.aclose()
    await events.aclose()
    assert index._items[next_turn.handle].generation == 2
    assert next_turn.handle in index._active


async def test_read_and_close_errors_are_credential_safe() -> None:
    runner, stream, _, _, _ = _runner()
    _, pending = await _started(runner, stream)
    stream.emit(RuntimeError("read-secret-marker"))
    with pytest.raises(CursorRunnerError, match="stream read failed") as error:
        await asyncio.wait_for(pending, 1)
    assert "read-secret-marker" not in str(error.value)

    class FailingCloseStream(_Stream):
        async def aclose(self) -> None:
            raise RuntimeError("close-secret-marker")

    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = FailingCloseStream()
    runner = CursorAgentRunner(stream, _request(index, turn), turn, index)
    events, pending = await _started(runner, stream)
    stream.emit(_turn_end(), _end())
    assert (await pending).kind == "turn_ended"
    with pytest.raises(CursorRunnerError, match="cleanup failed") as error:
        await asyncio.wait_for(anext(events), 1)
    assert "close-secret-marker" not in str(error.value)


async def test_data_after_end_stream_in_next_chunk_is_rejected() -> None:
    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = _Stream(auto_eof=False)
    runner = CursorAgentRunner(stream, _request(index, turn), turn, index)
    events, pending = await _started(runner, stream)
    stream.emit(_turn_end(), _end())
    assert (await pending).kind == "turn_ended"
    following = asyncio.create_task(_next_event(events))
    await asyncio.sleep(0)
    stream.emit(_interaction(1, _b(1, b"late")))
    with pytest.raises(ConnectProtocolError, match="after EndStream"):
        await asyncio.wait_for(following, 1)


async def test_two_calls_in_one_chunk_have_independent_one_time_results() -> None:
    runner, stream, _, _, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_mcp("call-1") + _exec(11, _b(3, b"call-2") + _b(5, b"lookup"), numeric_id=10))
    assert (await pending).kind == "function_call"
    assert (await anext(events)).kind == "function_call"
    runner.submit_tool_result(CursorToolResult("call-2", "second"))
    runner.submit_tool_result(CursorToolResult("call-1", "first"))
    assert (await anext(events)).kind == "tool_result_accepted"
    assert (await anext(events)).kind == "tool_result_accepted"
    await _finish_text(stream, events)


async def test_duplicate_in_second_frame_cannot_execute_again() -> None:
    runner, stream, _, _, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_mcp("call-1") + _exec(11, _b(3, b"call-1") + _b(5, b"lookup"), numeric_id=10))
    assert (await pending).kind == "function_call"
    with pytest.raises(CursorOwnershipError, match="pending or completed"):
        await asyncio.wait_for(anext(events), 1)


async def test_proto3_default_ids_and_token_delta_are_accepted() -> None:
    runner, stream, _, _, _ = _runner()
    events, pending = await _started(runner, stream)
    request_context_without_id = frame_connect(_b(2, _b(15, b"exec-0") + _b(10, b"")))
    stream.emit(request_context_without_id, _interaction(8), _turn_end(), _end())
    usage = await asyncio.wait_for(pending, 1)
    assert usage.usage is not None and usage.usage.token_delta == 0
    assert (await anext(events)).kind == "turn_ended"
    assert (await anext(events)).kind == "done"
    context_reply = next(payload for payload in stream.sent if _outer(payload)[0] == 2)
    _, exec_message = _outer(context_reply)
    assert any(number == 10 for number, _, _ in decode_proto_fields(exec_message))


async def test_empty_values_count_toward_argument_budget() -> None:
    runner, stream, _, _, _ = _runner()
    _, pending = await _started(runner, stream)
    values = b"".join(_b(1, b"") for _ in range(10_001))
    arguments = _b(2, _b(1, b"key") + _b(2, _b(6, values)))
    stream.emit(_mcp(arguments=arguments))
    with pytest.raises(CursorRunnerError, match="too many values"):
        await asyncio.wait_for(pending, 1)


async def test_unknown_informational_update_does_not_block_terminal() -> None:
    runner, stream, _, _, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_interaction(99, b"future"), _interaction(1, _b(1, b"ok")), _turn_end(), _end())
    assert (await pending).kind == "text"
    assert (await anext(events)).kind == "turn_ended"
    assert (await anext(events)).kind == "done"


async def test_close_during_terminal_cleanup_cannot_publish_done() -> None:
    class ControlledCloseStream(_Stream):
        def __init__(self) -> None:
            super().__init__()
            self.close_started = asyncio.Event()
            self.release_close = asyncio.Event()

        async def aclose(self) -> None:
            self.close_started.set()
            await self.release_close.wait()
            await super().aclose()

    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = ControlledCloseStream()
    runner = CursorAgentRunner(stream, _request(index, turn), turn, index)
    events, pending = await _started(runner, stream)
    stream.emit(_turn_end(), _end())
    assert (await pending).kind == "turn_ended"
    following = asyncio.create_task(_next_event(events))
    await asyncio.wait_for(stream.close_started.wait(), 1)
    closing = asyncio.create_task(runner.aclose())
    await asyncio.sleep(0)
    assert not closing.done()
    stream.release_close.set()
    await asyncio.wait_for(closing, 1)
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(following, 1)
    assert index.continue_turn(turn).generation == 2


async def test_generator_close_and_active_read_cancellation_release_tasks_and_turn() -> None:
    runner, stream, index, turn, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    await events.aclose()
    assert not runner._tasks
    assert stream.closed
    assert index.continue_turn(turn).generation == 2

    runner, stream, index, turn, _ = _runner()
    _, pending = await _started(runner, stream)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert not runner._tasks
    assert stream.closed
    assert index.continue_turn(turn).generation == 2


async def test_close_during_mcp_reply_waits_and_suppresses_stale_acceptance() -> None:
    class ControlledReplyStream(_Stream):
        def __init__(self) -> None:
            super().__init__()
            self.reply_started = asyncio.Event()
            self.release_reply = asyncio.Event()

        async def send_bytes(self, data: bytes) -> None:
            if self.sent:
                self.reply_started.set()
                await self.release_reply.wait()
                self.sent.append(data)
                return
            await super().send_bytes(data)

    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = ControlledReplyStream()
    runner = CursorAgentRunner(stream, _request(index, turn), turn, index)
    events, pending = await _started(runner, stream)
    stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    runner.submit_tool_result(CursorToolResult("call-1", "result"))
    following = asyncio.create_task(_next_event(events))
    await asyncio.wait_for(stream.reply_started.wait(), 1)
    closing = asyncio.create_task(runner.aclose())
    await asyncio.sleep(0)
    assert not closing.done()
    with pytest.raises(CursorOwnershipError, match="already active"):
        index.continue_turn(turn)
    stream.release_reply.set()
    await asyncio.wait_for(closing, 1)
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(following, 1)
    assert index.continue_turn(turn).generation == 2


async def test_close_during_initial_run_cannot_start_new_tasks() -> None:
    class ControlledRunStream(_Stream):
        def __init__(self) -> None:
            super().__init__()
            self.run_started = asyncio.Event()
            self.release_run = asyncio.Event()

        async def send_bytes(self, data: bytes) -> None:
            self.run_started.set()
            await self.release_run.wait()
            self.sent.append(data)

    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = ControlledRunStream()
    runner = CursorAgentRunner(stream, _request(index, turn), turn, index)
    events = runner.events()
    following = asyncio.create_task(_next_event(events))
    await asyncio.wait_for(stream.run_started.wait(), 1)
    closing = asyncio.create_task(runner.aclose())
    await asyncio.sleep(0)
    assert not closing.done()
    stream.release_run.set()
    await asyncio.wait_for(closing, 1)
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(following, 1)
    assert not runner._tasks
    assert index.continue_turn(turn).generation == 2


async def test_active_claim_blocks_unscoped_ownership_mutations() -> None:
    runner, stream, index, turn, _ = _runner()
    events, pending = await _started(runner, stream)
    stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    with pytest.raises(CursorOwnershipError, match="requires the active run claim"):
        index.consume_result(turn, "call-1")
    with pytest.raises(CursorOwnershipError, match="requires the active run claim"):
        index.finish(turn)
    with pytest.raises(CursorOwnershipError, match="requires the active run claim"):
        index.abort(turn)
    runner.submit_tool_result(CursorToolResult("call-1", "accepted"))
    assert (await anext(events)).kind == "tool_result_accepted"
    await runner.aclose()


async def test_concurrent_iterator_close_waits_for_first_cleanup() -> None:
    class ControlledIterator:
        def __init__(self) -> None:
            self.close_started = asyncio.Event()
            self.release_close = asyncio.Event()

        async def aclose(self) -> None:
            self.close_started.set()
            await self.release_close.wait()

    runner, _, _, _, _ = _runner()
    iterator = ControlledIterator()
    runner._iterator = iterator
    first = asyncio.create_task(runner.aclose())
    await asyncio.wait_for(iterator.close_started.wait(), 1)
    second = asyncio.create_task(runner.aclose())
    await asyncio.sleep(0)
    assert not second.done()
    iterator.release_close.set()
    await asyncio.wait_for(first, 1)
    await asyncio.wait_for(second, 1)


async def test_aclose_propagates_cancellation_after_bounded_cleanup() -> None:
    runner, _, _, _, _ = _runner()
    cleanup_started = asyncio.Event()
    release_cleanup = asyncio.Event()

    async def resisting_cleanup() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cleanup_started.set()
            await release_cleanup.wait()

    task = asyncio.create_task(resisting_cleanup())
    runner._tasks.add(task)
    closing = asyncio.create_task(runner.aclose())
    await asyncio.wait_for(cleanup_started.wait(), 1)
    closing.cancel()
    await asyncio.sleep(0)
    assert not closing.done()
    release_cleanup.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(closing, 1)


async def test_rejected_first_runner_releases_unclaimed_reservation() -> None:
    index = CursorOwnershipIndex()
    turn = _scope(index)
    request = replace(_request(index, turn), model="wrong-model")
    runner = CursorAgentRunner(_Stream(), request, turn, index)
    with pytest.raises(CursorOwnershipError, match="foreign to its conversation owner"):
        await anext(runner.events())
    await runner.aclose()
    assert index.continue_turn(turn).generation == 2


@pytest.mark.parametrize("combined", [False, True])
async def test_ready_result_precedes_terminal_regardless_of_chunk_boundary(combined: bool) -> None:
    runner, stream, _, _, _ = _runner()
    events, pending = await _started(runner, stream)
    if combined:
        stream.emit(_mcp() + _turn_end() + _end(), None)
    else:
        stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    if not combined:
        stream.emit(_turn_end(), _end())
    runner.submit_tool_result(CursorToolResult("call-1", "accepted"))
    assert (await asyncio.wait_for(anext(events), 1)).kind == "tool_result_accepted"
    assert (await anext(events)).kind == "turn_ended"
    assert (await anext(events)).kind == "done"


async def test_aclose_waits_only_write_not_consumer_task() -> None:
    class ControlledRunStream(_Stream):
        def __init__(self) -> None:
            super().__init__()
            self.run_started = asyncio.Event()
            self.release_run = asyncio.Event()

        async def send_bytes(self, data: bytes) -> None:
            self.run_started.set()
            await self.release_run.wait()
            self.sent.append(data)

    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = ControlledRunStream()
    runner = CursorAgentRunner(stream, _request(index, turn), turn, index)
    consumer_finished = asyncio.Event()
    consumer_completed = False

    async def consume() -> None:
        nonlocal consumer_completed
        async for _ in runner.events():
            pass
        consumer_finished.set()
        await asyncio.sleep(0.02)
        consumer_completed = True

    consumer = asyncio.create_task(consume())
    await asyncio.wait_for(stream.run_started.wait(), 1)
    closing = asyncio.create_task(runner.aclose())
    await asyncio.sleep(0)
    stream.release_run.set()
    await asyncio.wait_for(consumer_finished.wait(), 1)
    await asyncio.wait_for(closing, 1)
    await asyncio.wait_for(consumer, 1)
    assert consumer_completed
    assert index.continue_turn(turn).generation == 2


@pytest.mark.parametrize("combined", [False, True])
async def test_all_ready_results_precede_terminal_regardless_of_chunk_boundary(combined: bool) -> None:
    runner, stream, _, _, _ = _runner()
    events, pending = await _started(runner, stream)
    calls = _mcp("call-1") + _exec(11, _b(3, b"call-2") + _b(5, b"lookup"), numeric_id=10)
    calls += _exec(11, _b(3, b"call-3") + _b(5, b"lookup"), numeric_id=11)
    if combined:
        stream.emit(calls + _turn_end() + _end(), None)
    else:
        stream.emit(calls)
    assert (await pending).kind == "function_call"
    assert (await anext(events)).kind == "function_call"
    assert (await anext(events)).kind == "function_call"
    if not combined:
        stream.emit(_turn_end(), _end())
    for call_id in ("call-3", "call-2", "call-1"):
        runner.submit_tool_result(CursorToolResult(call_id, f"result-{call_id}"))
    for _ in range(3):
        assert (await asyncio.wait_for(anext(events), 1)).kind == "tool_result_accepted"
    assert (await anext(events)).kind == "turn_ended"
    assert (await anext(events)).kind == "done"


async def test_close_reaches_transport_when_cancelled_heartbeat_waits_for_it() -> None:
    class CloseDependentHeartbeatStream(_Stream):
        def __init__(self) -> None:
            super().__init__()
            self.heartbeat_started = asyncio.Event()
            self.close_released = asyncio.Event()

        async def send_bytes(self, data: bytes) -> None:
            if not self.sent:
                await super().send_bytes(data)
                return
            self.heartbeat_started.set()
            try:
                await self.close_released.wait()
            except asyncio.CancelledError:
                await self.close_released.wait()
            self.sent.append(data)

        async def aclose(self) -> None:
            self.close_released.set()
            await super().aclose()

    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = CloseDependentHeartbeatStream()
    runner = CursorAgentRunner(
        stream,
        _request(index, turn),
        turn,
        index,
        heartbeat_interval_seconds=0.01,
        close_timeout_seconds=0.01,
    )
    _, pending = await _started(runner, stream)
    await asyncio.wait_for(stream.heartbeat_started.wait(), 1)
    await asyncio.wait_for(runner.aclose(), 0.2)
    assert stream.close_released.is_set()
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(pending, 1)
    assert not runner._tasks
    assert not runner._operations
    assert index.continue_turn(turn).generation == 2


async def test_cancellation_resistant_iterator_does_not_block_stream_close() -> None:
    class ResistantIteratorStream(_Stream):
        def __init__(self) -> None:
            super().__init__()
            self.close_released = asyncio.Event()

        async def iter_bytes(self):
            try:
                async for chunk in super().iter_bytes():
                    yield chunk
            finally:
                try:
                    await self.close_released.wait()
                except asyncio.CancelledError:
                    await self.close_released.wait()

        async def aclose(self) -> None:
            self.close_released.set()
            await super().aclose()

    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = ResistantIteratorStream()
    runner = CursorAgentRunner(
        stream,
        _request(index, turn),
        turn,
        index,
        close_timeout_seconds=0.01,
    )
    _, pending = await _started(runner, stream)
    stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    await asyncio.wait_for(runner.aclose(), 0.2)
    assert stream.close_released.is_set()
    assert index.continue_turn(turn).generation == 2


async def test_late_close_completion_releases_claim_after_timeout() -> None:
    class LateCloseStream(_Stream):
        def __init__(self) -> None:
            super().__init__()
            self.close_started = asyncio.Event()
            self.release_close = asyncio.Event()

        async def aclose(self) -> None:
            self.close_started.set()
            try:
                await self.release_close.wait()
            except asyncio.CancelledError:
                await self.release_close.wait()
            self.closed = True

    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = LateCloseStream()
    runner = CursorAgentRunner(
        stream,
        _request(index, turn),
        turn,
        index,
        close_timeout_seconds=0.01,
    )
    index.validate_run(
        turn,
        upstream_model="upstream-model",
        conversation_id=index._items[turn.handle].upstream_uuid,
        claim=runner._claim,
    )
    runner._claimed = True
    runner._started = True
    closing = asyncio.create_task(runner.aclose())
    await asyncio.wait_for(stream.close_started.wait(), 1)
    with pytest.raises(CursorRunnerError, match="cleanup"):
        await asyncio.wait_for(closing, 0.2)
    with pytest.raises(CursorOwnershipError, match="already active"):
        index.continue_turn(turn)
    stream.release_close.set()
    assert runner._stream_close_task is not None
    await asyncio.wait_for(runner._stream_close_task, 1)
    for _ in range(100):
        try:
            next_turn = index.continue_turn(turn)
            break
        except CursorOwnershipError:
            await asyncio.sleep(0)
    else:
        raise AssertionError("late close did not release the old claim")
    assert next_turn.generation == 2


async def test_cancelled_stream_close_keeps_claim_until_retry_succeeds() -> None:
    class CancelThenCloseStream(_Stream):
        def __init__(self) -> None:
            super().__init__()
            self.close_started = asyncio.Event()
            self.close_calls = 0

        async def aclose(self) -> None:
            self.close_calls += 1
            self.close_started.set()
            if self.close_calls == 1:
                await asyncio.Event().wait()
            await super().aclose()

    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = CancelThenCloseStream()
    runner = CursorAgentRunner(
        stream,
        _request(index, turn),
        turn,
        index,
        close_timeout_seconds=0.01,
    )
    _, pending = await _started(runner, stream)
    stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    with pytest.raises(CursorRunnerError, match="cleanup failed"):
        await asyncio.wait_for(runner.aclose(), 0.2)
    assert not stream.closed
    with pytest.raises(CursorOwnershipError, match="already active"):
        index.continue_turn(turn)

    await asyncio.wait_for(runner.aclose(), 0.2)
    assert stream.closed
    assert index.continue_turn(turn).generation == 2


async def test_oversized_exec_id_is_rejected_before_context_reply() -> None:
    runner, stream, _, _, _ = _runner()
    _, pending = await _started(runner, stream)
    stream.emit(_exec(10, b"", numeric_id=0xFFFFFFFF, exec_id="x" * 1025))
    with pytest.raises(CursorRunnerError, match="exec ID exceeds its bound"):
        await asyncio.wait_for(pending, 1)
    assert len(stream.sent) == 1


async def test_park_after_function_call_completes_without_client_side_reply() -> None:
    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = _Stream()
    runner = CursorAgentRunner(
        stream,
        _request(index, turn),
        turn,
        index,
        park_after_function_call=True,
    )
    events, pending = await _started(runner, stream)
    stream.emit(_mcp())
    assert (await pending).kind == "function_call"
    assert (await anext(events)).kind == "done"
    assert stream.closed
    assert index.continue_turn(turn).generation == 2
    with pytest.raises(CursorOwnershipError, match="foreign, duplicated or late"):
        runner.submit_tool_result(CursorToolResult("call-1", "late"))


async def test_close_during_park_drain_blocks_function_publication() -> None:
    waiting = asyncio.Event()
    release = asyncio.Event()

    class ParkScheduler(RealScheduler):
        @staticmethod
        async def wait[F: asyncio.Future[Any]](
            fs: Iterable[F], *, timeout: float | None = None, return_when: str = asyncio.ALL_COMPLETED
        ) -> tuple[set[F], set[F]]:
            if timeout == 0:
                waiting.set()
                await release.wait()
            return await asyncio.wait(fs, timeout=timeout, return_when=return_when)

    scheduler = ParkScheduler()
    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = _Stream()
    runner = CursorAgentRunner(
        stream,
        _request(index, turn),
        turn,
        index,
        scheduler=scheduler,
        park_after_function_call=True,
    )
    events, pending = await _started(runner, stream)
    stream.emit(_mcp())
    await asyncio.wait_for(waiting.wait(), 1)
    await runner.aclose()
    release.set()
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(pending, 1)


async def test_park_rejects_partial_terminal_at_eof() -> None:
    index = CursorOwnershipIndex()
    turn = _scope(index)
    stream = _Stream()
    runner = CursorAgentRunner(
        stream,
        _request(index, turn),
        turn,
        index,
        park_after_function_call=True,
    )
    events, pending = await _started(runner, stream)
    stream.emit(_mcp(), b"\x02\x00\x00", None)
    with pytest.raises(ConnectProtocolError, match="complete EndStream"):
        await asyncio.wait_for(pending, 1)
