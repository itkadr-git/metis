"""Generation-owned Cursor Agent v1 stream runner."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import struct
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, overload
from uuid import uuid4

from app.core.clients.cursor_agent_v1.connect import (
    ConnectDecoder,
    ConnectProtocolError,
    decode_connect_payload,
    frame_connect,
    parse_connect_end_stream,
)
from app.core.clients.cursor_agent_v1.wire import (
    CURSOR_MAX_EXEC_ID_BYTES,
    CursorRunRequest,
    CursorToolResult,
    CursorWireError,
    decode_proto_fields,
    encode_heartbeat,
    encode_kv_get_result,
    encode_kv_set_result,
    encode_mcp_result,
    encode_request_context_result,
    encode_run_request,
)
from app.core.clock import REAL_SCHEDULER, Scheduler
from app.core.utils.shared_future import _await_cleanup_deferring_cancellation
from app.modules.model_sources.cursor_ownership import (
    CursorOwnershipError,
    CursorOwnershipIndex,
    CursorTurn,
    PendingCursorCall,
)


class CursorRunnerError(ValueError):
    pass


class CursorRunnerTransportError(CursorRunnerError):
    pass


class CursorBidirectionalStream(Protocol):
    status: int

    async def send_bytes(self, data: bytes) -> None: ...

    def iter_bytes(self) -> AsyncIterator[bytes]: ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True, slots=True)
class CursorFunctionCall:
    call_id: str
    name: str
    arguments_json: str


@dataclass(frozen=True, slots=True)
class CursorUsage:
    token_delta: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    cache_write_tokens: int | None = None
    reasoning_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class CursorRunnerEvent:
    kind: Literal[
        "text",
        "thinking",
        "thinking_completed",
        "usage",
        "turn_ended",
        "checkpoint",
        "function_call",
        "tool_result_accepted",
        "done",
    ]
    text: str | None = None
    call: CursorFunctionCall | None = None
    result: CursorToolResult | None = None
    checkpoint: bytes | None = None
    blobs: Mapping[str, bytes] | None = None
    usage: CursorUsage | None = None


@dataclass(frozen=True, slots=True)
class _PendingExec:
    numeric_id: int
    exec_id: str
    call: PendingCursorCall


def _field(data: bytes, number: int, wire_type: int) -> int | bytes | None:
    matches = [(kind, value) for found, kind, value in decode_proto_fields(data) if found == number]
    if not matches:
        return None
    if len(matches) != 1 or matches[0][0] != wire_type:
        raise CursorRunnerError("Cursor Agent v1 protobuf field is duplicated or has the wrong wire type")
    return matches[0][1]


@overload
def _bytes(data: bytes, number: int, *, required: Literal[True]) -> bytes: ...


@overload
def _bytes(data: bytes, number: int, *, required: Literal[False] = False) -> bytes | None: ...


def _bytes(data: bytes, number: int, *, required: bool = False) -> bytes | None:
    value = _field(data, number, 2)
    if value is None:
        if required:
            raise CursorRunnerError("Cursor Agent v1 protobuf bytes field is missing")
        return None
    if not isinstance(value, bytes):
        raise CursorRunnerError("Cursor Agent v1 protobuf bytes field is invalid")
    return value


def _varint(data: bytes, number: int, *, maximum: int = 0xFFFFFFFFFFFFFFFF) -> int | None:
    value = _field(data, number, 0)
    if value is None:
        return None
    if not isinstance(value, int) or value > maximum:
        raise CursorRunnerError("Cursor Agent v1 protobuf integer is invalid")
    return value


def _text(data: bytes, number: int) -> str:
    raw = _bytes(data, number)
    if raw is None:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise CursorRunnerError("Cursor Agent v1 text is not valid UTF-8") from None


def _one_operation(
    data: bytes, operations: set[int], *, ignored: set[int], allow_unknown: bool = False
) -> tuple[int, bytes] | None:
    found = [(number, value) for number, kind, value in decode_proto_fields(data) if number not in ignored]
    known = [(number, value) for number, value in found if number in operations]
    if len(known) > 1:
        raise CursorRunnerError("Cursor Agent v1 message carries multiple operations")
    if known:
        number, value = known[0]
        if not isinstance(value, bytes):
            raise CursorRunnerError("Cursor Agent v1 operation is invalid")
        return number, value
    if found and not allow_unknown:
        raise CursorRunnerError("Cursor Agent v1 requested an unsupported operation")
    return None


def _decode_proto_value(raw: bytes, *, depth: int = 0, budget: list[int] | None = None) -> object:
    if depth > 32:
        raise CursorRunnerError("Cursor Agent v1 tool arguments are nested too deeply")
    if budget is None:
        budget = [10_000]
    budget[0] -= 1
    if budget[0] < 0:
        raise CursorRunnerError("Cursor Agent v1 tool arguments have too many values")
    if not raw:
        return None
    try:
        fields = decode_proto_fields(raw)
    except CursorWireError:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    recognized = [(number, kind, value) for number, kind, value in fields if 1 <= number <= 6]
    if not recognized:
        return None
    if len(recognized) != 1:
        raise CursorRunnerError("Cursor Agent v1 tool argument has multiple value variants")
    number, kind, value = recognized[0]
    if number == 1 and kind == 0 and value == 0:
        return None
    if number == 2 and kind == 1 and isinstance(value, bytes):
        result = struct.unpack("<d", value)[0]
        if not math.isfinite(result):
            raise CursorRunnerError("Cursor Agent v1 tool argument number is not finite")
        return result
    if number == 3 and kind == 2 and isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            raise CursorRunnerError("Cursor Agent v1 tool argument string is not UTF-8") from None
    if number == 4 and kind == 0 and value in (0, 1):
        return bool(value)
    if number == 5 and kind == 2 and isinstance(value, bytes):
        result: dict[str, object] = {}
        for entry_number, entry_kind, entry in decode_proto_fields(value):
            if entry_number != 1 or entry_kind != 2 or not isinstance(entry, bytes):
                continue
            key = _text(entry, 1)
            encoded = _bytes(entry, 2, required=True)
            if key in result:
                raise CursorRunnerError("Cursor Agent v1 tool argument object has duplicate keys")
            result[key] = _decode_proto_value(encoded, depth=depth + 1, budget=budget)
        return result
    if number == 6 and kind == 2 and isinstance(value, bytes):
        items = []
        for item_number, item_kind, item in decode_proto_fields(value):
            if item_number == 1 and item_kind == 2 and isinstance(item, bytes):
                items.append(_decode_proto_value(item, depth=depth + 1, budget=budget))
        return items
    raise CursorRunnerError("Cursor Agent v1 tool argument value is invalid")


class CursorAgentRunner:
    def __init__(
        self,
        stream: CursorBidirectionalStream,
        request: CursorRunRequest,
        turn: CursorTurn,
        ownership: CursorOwnershipIndex,
        *,
        initial_run_claim: str | None = None,
        scheduler: Scheduler = REAL_SCHEDULER,
        heartbeat_interval_seconds: float = 5.0,
        idle_timeout_seconds: float = 300.0,
        close_timeout_seconds: float = 5.0,
        max_pending_calls: int = 128,
        park_after_function_call: bool = False,
        max_queued_results: int = 128,
        max_blobs: int = 4096,
        max_blob_bytes: int = 64 * 1024 * 1024,
    ) -> None:
        if min(heartbeat_interval_seconds, idle_timeout_seconds, close_timeout_seconds) <= 0:
            raise ValueError("Cursor runner timeouts must be positive")
        if min(max_pending_calls, max_queued_results, max_blobs, max_blob_bytes) <= 0:
            raise ValueError("Cursor runner bounds must be positive")
        self._stream = stream
        self._request = request
        self._turn = turn
        self._ownership = ownership
        self._scheduler = scheduler
        self._heartbeat_interval = heartbeat_interval_seconds
        self._idle_timeout = idle_timeout_seconds
        self._close_timeout = close_timeout_seconds
        self._max_pending_calls = max_pending_calls
        self._park_after_function_call = park_after_function_call
        self._max_blobs = max_blobs
        self._max_blob_bytes = max_blob_bytes
        self._results: asyncio.Queue[CursorToolResult] = asyncio.Queue(maxsize=max_queued_results)
        self._pending: dict[str, _PendingExec] = {}
        self._queued_result_ids: set[str] = set()
        self._decoder = ConnectDecoder()
        self._started = False
        self._closed = False
        self._completed = False
        self._turn_ended = False
        self._end_stream_received = False
        self._claim = initial_run_claim if initial_run_claim is not None else uuid4().hex
        self._claimed = initial_run_claim is not None
        self._stream_closed = False
        self._stream_close_task: asyncio.Task[None] | None = None
        self._iterator: AsyncIterator[bytes] | None = None
        self._iterator_closed = False
        self._iterator_close_task: asyncio.Task[None] | None = None
        self._cleanup_finalized = False
        self._close_lock = asyncio.Lock()
        self._iterator_close_lock = asyncio.Lock()
        self._operations: set[asyncio.Task[None]] = set()
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[object]] = set()
        self._blob_bytes = sum(len(blob) for blob in request.blob_store.values())
        if len(request.blob_store) > max_blobs or self._blob_bytes > max_blob_bytes:
            raise CursorRunnerError("Cursor Agent v1 history blob store exceeds its bound")

    def submit_tool_result(self, result: CursorToolResult) -> None:
        call_id = result.tool_call_id
        if (
            self._closed
            or not self._claimed
            or not self._ownership.claim_is_current(self._turn, self._claim)
            or not call_id
            or call_id not in self._pending
            or call_id in self._queued_result_ids
        ):
            raise CursorOwnershipError("Cursor tool result is foreign, duplicated or late")
        try:
            self._results.put_nowait(result)
        except asyncio.QueueFull:
            raise CursorRunnerError("Cursor Agent v1 tool result queue is full") from None
        self._queued_result_ids.add(call_id)

    async def aclose(self) -> None:
        self._closed = True
        cancellation = None
        failure = None
        for cleanup in (
            self._cancel_tasks_suppressing,
            self._close_iterator_suppressing,
            self._close_stream,
            self._wait_operations,
            self._cancel_tasks,
        ):
            try:
                marker = await _await_cleanup_deferring_cancellation(cleanup(), scheduler=self._scheduler)
            except Exception as exc:
                failure = failure or exc
            else:
                cancellation = cancellation or marker
        self._cleanup_finalized = True
        self._abort_claimed_turn()
        if self._has_active_operations() or self._has_active_tasks():
            failure = failure or CursorRunnerError("Cursor Agent v1 task cleanup did not settle")
        if failure is not None:
            raise failure
        if cancellation is not None:
            raise cancellation

    async def events(self) -> AsyncIterator[CursorRunnerEvent]:
        if self._started:
            raise CursorRunnerError("Cursor Agent v1 runner can be consumed only once")
        if self._closed:
            raise CursorRunnerError("Cursor Agent v1 runner is closed")
        self._started = True
        read_task: asyncio.Task[bytes] | None = None
        result_task: asyncio.Task[CursorToolResult] | None = None
        try:
            if self._claimed:
                self._require_current()
            self._ownership.validate_run(
                self._turn,
                upstream_model=self._request.model,
                conversation_id=self._request.conversation_id,
                claim=self._claim,
            )
            send_run = not self._claimed
            self._claimed = True
            if self._stream.status != 200:
                raise CursorRunnerError("Cursor Agent v1 runner requires an open successful stream")
            if send_run:
                run_payload = encode_run_request(self._request)
                self._blob_bytes = sum(len(blob) for blob in self._request.blob_store.values())
                if len(self._request.blob_store) > self._max_blobs or self._blob_bytes > self._max_blob_bytes:
                    raise CursorRunnerError("Cursor Agent v1 history blob store exceeds its bound")
                await self._send(run_payload)
            if self._closed:
                return
            self._require_current()
            self._heartbeat_task = self._track(self._heartbeats(), name="cursor-agent-heartbeat")
            try:
                self._iterator = self._stream.iter_bytes()
            except Exception:
                raise CursorRunnerTransportError("Cursor Agent v1 stream read failed") from None
            read_task = self._track(anext(self._iterator), name="cursor-agent-read")
            result_task = self._track(self._results.get(), name="cursor-agent-result")
            while True:
                assert read_task is not None and result_task is not None
                waiting = {read_task, result_task}
                if self._heartbeat_task is not None:
                    waiting.add(self._heartbeat_task)
                done, _ = await self._scheduler.wait(
                    waiting, timeout=self._idle_timeout, return_when=asyncio.FIRST_COMPLETED
                )
                if self._closed:
                    return
                if not done:
                    if self._pending:
                        continue
                    raise CursorRunnerError("Cursor Agent v1 stream exceeded its idle timeout")
                if self._heartbeat_task in done:
                    self._heartbeat_task.result()
                if result_task in done:
                    result = result_task.result()
                    result_task = None
                    await self._send_tool_result(result)
                    if self._closed:
                        return
                    self._require_current()
                    yield CursorRunnerEvent("tool_result_accepted", result=result)
                    if self._closed:
                        return
                    result_task = self._track(self._results.get(), name="cursor-agent-result")
                if read_task not in done:
                    continue
                try:
                    chunk = read_task.result()
                except StopAsyncIteration:
                    if self._closed:
                        return
                    self._decoder.finish()
                    if not self._end_stream_received:
                        raise CursorRunnerError("Cursor Agent v1 stream ended before completion")
                    await self._succeed()
                    if self._completed:
                        yield CursorRunnerEvent("done")
                    return
                except asyncio.CancelledError:
                    raise
                except Exception:
                    raise CursorRunnerTransportError("Cursor Agent v1 stream read failed") from None
                read_task = None
                frames = self._decoder.feed(chunk)
                for frame_index, frame in enumerate(frames):
                    if self._closed:
                        return
                    while True:
                        assert result_task is not None
                        ready_result, result_task = self._take_ready_result(result_task)
                        if ready_result is None:
                            assert result_task is not None
                            break
                        await self._send_tool_result(ready_result)
                        if self._closed:
                            return
                        self._require_current()
                        yield CursorRunnerEvent("tool_result_accepted", result=ready_result)
                        if self._closed:
                            return
                        result_task = self._track(self._results.get(), name="cursor-agent-result")
                    self._require_current()
                    if frame.is_end_stream:
                        parse_connect_end_stream(decode_connect_payload(frame))
                        if not self._turn_ended:
                            raise CursorRunnerError("Cursor Agent v1 stream ended before turnEnded")
                        if self._pending:
                            raise CursorRunnerError("Cursor Agent v1 stream ended with pending tool calls")
                        self._end_stream_received = True
                        if self._heartbeat_task is not None:
                            self._heartbeat_task.cancel()
                            self._heartbeat_task = None
                        continue
                    if self._end_stream_received:
                        raise ConnectProtocolError("Cursor Agent v1 received data after EndStream")
                    events = await self._handle_payload(decode_connect_payload(frame))
                    if self._closed:
                        return
                    self._require_current()
                    for event in events:
                        if self._park_after_function_call and event.kind == "function_call":
                            usage_events: list[CursorRunnerEvent] = []
                            for remaining in frames[frame_index + 1 :]:
                                if (usage := self._park_usage_event(remaining)) is not None:
                                    usage_events.append(usage)
                            terminal_received = False
                            for _ in range(64):
                                read_task = self._track(anext(self._iterator), name="cursor-agent-read")
                                ready, _ = await self._scheduler.wait({read_task}, timeout=0)
                                if self._closed:
                                    return
                                if read_task not in ready:
                                    break
                                try:
                                    next_chunk = read_task.result()
                                except StopAsyncIteration:
                                    self._decoder.finish(allow_unterminated=True)
                                    read_task = None
                                    break
                                except asyncio.CancelledError:
                                    raise
                                except Exception:
                                    raise CursorRunnerTransportError("Cursor Agent v1 stream read failed") from None
                                for next_frame in self._decoder.feed(next_chunk):
                                    if (usage := self._park_usage_event(next_frame)) is not None:
                                        usage_events.append(usage)
                                    if next_frame.is_end_stream:
                                        terminal_received = True
                                read_task = None
                            else:
                                if not terminal_received:
                                    raise CursorRunnerError("Cursor Agent v1 park drain limit is exhausted")
                            if terminal_received and read_task is None:
                                read_task = self._track(anext(self._iterator), name="cursor-agent-read")
                                ready, _ = await self._scheduler.wait({read_task}, timeout=0)
                                if self._closed:
                                    return
                                if read_task in ready:
                                    try:
                                        trailing_chunk = read_task.result()
                                    except StopAsyncIteration:
                                        read_task = None
                                    except asyncio.CancelledError:
                                        raise
                                    except Exception:
                                        raise CursorRunnerTransportError("Cursor Agent v1 stream read failed") from None
                                    else:
                                        self._decoder.feed(trailing_chunk)
                                        read_task = None
                            if self._closed:
                                return
                            self._require_current()
                            for usage_event in usage_events:
                                yield usage_event
                                if self._closed:
                                    return
                            yield event
                            if self._closed:
                                return
                            await self._succeed()
                            if self._completed:
                                yield CursorRunnerEvent("done")
                            return
                        yield event
                        if self._closed:
                            return
                if self._closed:
                    return
                read_task = self._track(anext(self._iterator), name="cursor-agent-read")
        finally:
            self._closed = True
            for task in (read_task, result_task, self._heartbeat_task):
                if task is not None:
                    task.cancel()
            await _await_cleanup_deferring_cancellation(self._cancel_tasks_suppressing(), scheduler=self._scheduler)
            await _await_cleanup_deferring_cancellation(self._close_iterator_suppressing(), scheduler=self._scheduler)
            await _await_cleanup_deferring_cancellation(self._close_stream_suppressing(), scheduler=self._scheduler)
            await _await_cleanup_deferring_cancellation(self._wait_operations_suppressing(), scheduler=self._scheduler)
            await _await_cleanup_deferring_cancellation(self._cancel_tasks_suppressing(), scheduler=self._scheduler)
            self._cleanup_finalized = True
            self._abort_claimed_turn()

    def _task_done(self, task: asyncio.Task[object]) -> None:
        self._tasks.discard(task)
        self._release_claim_after_cleanup()

    def _operation_done(self, operation: asyncio.Task[None]) -> None:
        self._operations.discard(operation)
        self._release_claim_after_cleanup()

    def _release_claim_after_cleanup(self) -> None:
        if self._closed and self._cleanup_finalized:
            self._abort_claimed_turn()

    def _has_active_operations(self) -> bool:
        return any(not operation.done() for operation in self._operations)

    def _has_active_tasks(self) -> bool:
        return any(not task.done() for task in self._tasks)

    def _abort_claimed_turn(self) -> None:
        if self._has_active_operations() or self._has_active_tasks():
            return
        if self._claimed and not self._completed and not self._stream_closed:
            return
        try:
            if self._claimed and not self._completed:
                self._ownership.abort(self._turn, claim=self._claim)
            elif not self._completed:
                self._ownership.abort_unclaimed(self._turn)
        except CursorOwnershipError:
            pass

    def _track[T](self, awaitable, *, name: str) -> asyncio.Task[T]:
        task = self._scheduler.create_task(awaitable, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)
        return task

    async def _cancel_tasks(self) -> None:
        tasks = tuple(task for task in self._tasks if not task.done() and not task.get_name().endswith("-close"))
        for task in tasks:
            task.cancel()
        if not tasks:
            return
        _, pending = await self._scheduler.wait(tasks, timeout=self._close_timeout)
        self._tasks.difference_update(task for task in tasks if task.done())
        if pending:
            for task in pending:
                task.cancel()
            raise CursorRunnerError("Cursor Agent v1 task cancellation did not settle")

    async def _cancel_tasks_suppressing(self) -> None:
        try:
            await self._cancel_tasks()
        except Exception:
            pass

    async def _wait_operations(self) -> None:
        operations = tuple(task for task in self._operations if not task.done())
        if not operations:
            return
        _, pending = await self._scheduler.wait(operations, timeout=self._close_timeout)
        self._operations.difference_update(operation for operation in operations if operation.done())
        if pending:
            for operation in pending:
                operation.cancel()
            raise CursorRunnerError("Cursor Agent v1 operation cleanup failed")

    async def _wait_operations_suppressing(self) -> None:
        try:
            await self._wait_operations()
        except Exception:
            pass

    async def _heartbeats(self) -> None:
        while not self._closed:
            await self._scheduler.sleep(self._heartbeat_interval)
            if not self._closed:
                await self._send(encode_heartbeat())

    async def _send(self, payload: bytes) -> None:
        if self._closed:
            raise CursorRunnerError("Cursor Agent v1 runner is closed")
        self._require_current()
        try:
            operation = self._scheduler.create_task(
                self._stream.send_bytes(frame_connect(payload)), name="cursor-agent-write"
            )
        except (ConnectProtocolError, CursorWireError):
            raise
        except Exception:
            raise CursorRunnerTransportError("Cursor Agent v1 stream write failed") from None
        self._operations.add(operation)
        operation.add_done_callback(self._operation_done)
        try:
            await operation
        except asyncio.CancelledError:
            raise
        except Exception:
            raise CursorRunnerTransportError("Cursor Agent v1 stream write failed") from None
        finally:
            self._operations.discard(operation)

    def _require_current(self) -> None:
        if not self._claimed or not self._ownership.claim_is_current(self._turn, self._claim):
            raise CursorOwnershipError("Cursor conversation is unavailable, foreign or stale")

    def _take_ready_result(
        self, task: asyncio.Task[CursorToolResult]
    ) -> tuple[CursorToolResult | None, asyncio.Task[CursorToolResult] | None]:
        if task.done():
            return task.result(), None
        if self._results.empty():
            return None, task
        task.cancel()
        return self._results.get_nowait(), None

    async def _send_tool_result(self, result: CursorToolResult) -> None:
        call_id = result.tool_call_id
        if self._end_stream_received:
            raise CursorOwnershipError("Cursor tool result is foreign, duplicated or late")
        self._require_current()
        pending = self._pending.get(call_id)
        if pending is None:
            raise CursorOwnershipError("Cursor tool result is foreign, duplicated or late")
        self._ownership.consume_result(self._turn, call_id, claim=self._claim)
        try:
            payload = encode_mcp_result(pending.numeric_id, pending.exec_id, result)
            await self._send(payload)
        finally:
            self._queued_result_ids.discard(call_id)
            self._pending.pop(call_id, None)

    async def _succeed(self) -> None:
        self._require_current()
        await self._close_stream()
        await self._wait_operations()
        if self._closed:
            return
        self._require_current()
        self._ownership.finish(self._turn, claim=self._claim)
        self._completed = True
        self._closed = True
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
        await self._cancel_tasks()

    async def _close_stream(self) -> None:
        async with self._close_lock:
            if self._stream_closed:
                return
            if self._stream_close_task is None or self._stream_close_task.done():
                self._stream_close_task = self._track(self._close_stream_operation(), name="cursor-agent-stream-close")
            close_task = self._stream_close_task
        _, pending = await self._scheduler.wait({close_task}, timeout=self._close_timeout)
        if pending:
            close_task.cancel()
            raise CursorRunnerError("Cursor Agent v1 stream cleanup failed")
        try:
            close_task.result()
        except asyncio.CancelledError:
            raise CursorRunnerError("Cursor Agent v1 stream cleanup failed") from None
        except Exception:
            raise CursorRunnerError("Cursor Agent v1 stream cleanup failed") from None

    async def _close_stream_operation(self) -> None:
        await self._stream.aclose()
        self._stream_closed = True

    async def _close_iterator_suppressing(self) -> None:
        async with self._iterator_close_lock:
            if self._iterator_closed or self._iterator is None:
                return
            close = getattr(self._iterator, "aclose", None)
            if close is None:
                self._iterator = None
                self._iterator_closed = True
                return
            if self._iterator_close_task is None or self._iterator_close_task.done():
                self._iterator_close_task = self._track(
                    self._close_iterator_operation(close), name="cursor-agent-iterator-close"
                )
            close_task = self._iterator_close_task
        _, pending = await self._scheduler.wait({close_task}, timeout=self._close_timeout)
        if pending:
            close_task.cancel()

    async def _close_iterator_operation(self, close: Callable[[], Awaitable[object]]) -> None:
        try:
            await close()
        except Exception:
            return
        self._iterator = None
        self._iterator_closed = True

    async def _close_stream_suppressing(self) -> None:
        try:
            await self._close_stream()
        except Exception:
            pass

    def _park_usage_event(self, frame) -> CursorRunnerEvent | None:
        if frame.is_end_stream:
            parse_connect_end_stream(decode_connect_payload(frame))
            return None
        payload = decode_connect_payload(frame)
        if any(number == 5 for number, _, _ in decode_proto_fields(payload)):
            raise CursorRunnerError("Cursor Agent v1 upstream aborted execution")
        interaction = next(
            (value for number, kind, value in decode_proto_fields(payload) if number == 1 and kind == 2),
            None,
        )
        if not isinstance(interaction, bytes):
            return None
        return next(
            (event for event in self._handle_interaction(interaction) if event.kind in ("turn_ended", "usage")),
            None,
        )

    async def _handle_payload(self, payload: bytes) -> list[CursorRunnerEvent]:
        operation = _one_operation(payload, {1, 2, 3, 4, 5, 7}, ignored=set(), allow_unknown=True)
        if operation is None:
            return []
        number, data = operation
        if number == 1:
            return self._handle_interaction(data)
        if number == 2:
            return await self._handle_exec(data)
        if number == 3:
            return [CursorRunnerEvent("checkpoint", checkpoint=bytes(data), blobs=dict(self._request.blob_store))]
        if number == 4:
            return await self._handle_kv(data)
        if number == 5:
            raise CursorRunnerError("Cursor Agent v1 upstream aborted execution")
        raise CursorRunnerError("Cursor Agent v1 interactive queries are unsupported")

    def _handle_interaction(self, data: bytes) -> list[CursorRunnerEvent]:
        operation = _one_operation(
            data,
            {1, 2, 3, 4, 5, 7, 8, 14, 15},
            ignored={6, 9, 10, 11, 12, 13, 16, 17},
            allow_unknown=True,
        )
        if operation is None:
            return []
        number, update = operation
        if number in (2, 3, 7, 15):
            return []
        if number == 1:
            text = _text(update, 1)
            return [CursorRunnerEvent("text", text=text)] if text else []
        if number == 4:
            text = _text(update, 1)
            return [CursorRunnerEvent("thinking", text=text)] if text else []
        if number == 5:
            return [CursorRunnerEvent("thinking_completed")]
        if number == 8:
            tokens = _varint(update, 1, maximum=0x7FFFFFFF) or 0
            return [CursorRunnerEvent("usage", usage=CursorUsage(token_delta=tokens))]
        if number == 14:
            self._turn_ended = True
            values = [_varint(update, field, maximum=0x7FFFFFFFFFFFFFFF) for field in range(1, 6)]
            return [CursorRunnerEvent("turn_ended", usage=CursorUsage(None, *values))]
        raise CursorRunnerError("Cursor Agent v1 interaction update is unsupported")

    async def _handle_exec(self, data: bytes) -> list[CursorRunnerEvent]:
        numeric_id = _varint(data, 1, maximum=0xFFFFFFFF) or 0
        exec_id = _text(data, 15)
        if len(exec_id.encode("utf-8")) > CURSOR_MAX_EXEC_ID_BYTES:
            raise CursorRunnerError("Cursor Agent v1 exec ID exceeds its bound")
        operation = _one_operation(data, {10, 11}, ignored={1, 15, 19, 55})
        if operation is None:
            raise CursorRunnerError("Cursor Agent v1 exec operation is missing")
        number, args = operation
        if number == 10:
            await self._send(encode_request_context_result(self._request, numeric_id=numeric_id, exec_id=exec_id))
            return []
        call_id = _text(args, 3)
        name = _text(args, 5) or _text(args, 1)
        if not call_id or not name or not exec_id:
            raise CursorRunnerError("Cursor Agent v1 MCP call identity is incomplete")
        if name not in {tool.name for tool in self._request.tools}:
            raise CursorRunnerError("Cursor Agent v1 requested an undeclared caller tool")
        arguments: dict[str, object] = {}
        budget = [10_000]
        for entry_number, entry_kind, entry in decode_proto_fields(args):
            if entry_number != 2:
                continue
            if entry_kind != 2 or not isinstance(entry, bytes):
                raise CursorRunnerError("Cursor Agent v1 MCP argument entry is invalid")
            key = _text(entry, 1)
            encoded = _bytes(entry, 2, required=True)
            if key in arguments:
                raise CursorRunnerError("Cursor Agent v1 MCP argument is duplicated")
            arguments[key] = _decode_proto_value(encoded, budget=budget)
        try:
            arguments_json = json.dumps(arguments, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError):
            raise CursorRunnerError("Cursor Agent v1 MCP arguments cannot be encoded") from None
        if call_id in self._pending:
            raise CursorOwnershipError("Cursor tool call is already pending or completed")
        if len(self._pending) >= self._max_pending_calls:
            raise CursorRunnerError("Cursor Agent v1 pending tool call limit is exhausted")
        if any(pending.numeric_id == numeric_id for pending in self._pending.values()):
            raise CursorRunnerError("Cursor Agent v1 numeric exec ID is already pending")
        call = PendingCursorCall(call_id, call_id, name, hashlib.sha256(arguments_json.encode("ascii")).digest())
        self._ownership.register_calls(self._turn, {call_id: call}, claim=self._claim)
        self._pending[call_id] = _PendingExec(numeric_id, exec_id, call)
        return [CursorRunnerEvent("function_call", call=CursorFunctionCall(call_id, name, arguments_json))]

    async def _handle_kv(self, data: bytes) -> list[CursorRunnerEvent]:
        numeric_id = _varint(data, 1, maximum=0xFFFFFFFF) or 0
        operation = _one_operation(data, {2, 3}, ignored={1, 4})
        if operation is None:
            raise CursorRunnerError("Cursor Agent v1 KV operation is missing")
        number, args = operation
        blob_id = _bytes(args, 1, required=True)
        if len(blob_id) != 32:
            raise CursorRunnerError("Cursor Agent v1 blob ID is invalid")
        key = blob_id.hex()
        if number == 2:
            await self._send(encode_kv_get_result(numeric_id, self._request.blob_store.get(key)))
            return []
        blob = _bytes(args, 2, required=True)
        previous = self._request.blob_store.get(key)
        new_size = self._blob_bytes - (len(previous) if previous is not None else 0) + len(blob)
        if (previous is None and len(self._request.blob_store) >= self._max_blobs) or new_size > self._max_blob_bytes:
            raise CursorRunnerError("Cursor Agent v1 history blob store exceeds its bound")
        self._request.blob_store[key] = bytes(blob)
        self._blob_bytes = new_size
        await self._send(encode_kv_set_result(numeric_id))
        return []
