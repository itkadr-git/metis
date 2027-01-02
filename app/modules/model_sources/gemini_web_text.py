"""One owner-scoped Gemini Web text conversation over an injected snapshot source."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol

from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.utils.json_guards import is_json_mapping
from app.core.utils.shared_future import _await_result_deferring_cancellation
from app.modules.model_sources.forwarding import (
    ERROR_MODEL_SOURCE_RESPONSE_FAILED,
    ERROR_MODEL_SOURCE_RESPONSE_INVALID,
    ERROR_MODEL_SOURCE_STREAM_TRUNCATED,
    SOURCE_CONNECT_DEADLINE_SECONDS,
    SOURCE_FIRST_FRAME_DEADLINE_SECONDS,
    SourceResponsesCompletion,
    SourceTerminalFailure,
    SourceUsageHolder,
    source_stream_idle_seconds,
)
from app.modules.model_sources.gemini_projection import GeminiTextProjector
from app.modules.model_sources.gemini_request import gemini_request_options, message_parts
from app.modules.model_sources.gemini_tools import GEMINI_MAX_PARTS

_MAX_SNAPSHOTS = GEMINI_MAX_PARTS
_MAX_SNAPSHOT_BYTES = 1024 * 1024
_MAX_WIRE_BYTES = 64 * 1024 * 1024
_MAX_HISTORY_BYTES = 16 * 1024 * 1024
_TOTAL_SECONDS = 600.0
_INVALID = SourceTerminalFailure(502, ERROR_MODEL_SOURCE_RESPONSE_INVALID, "Invalid Gemini Web reply.")
_TRUNCATED = SourceTerminalFailure(502, ERROR_MODEL_SOURCE_STREAM_TRUNCATED, "Gemini Web ended before completion.")
_FAILED = SourceTerminalFailure(502, ERROR_MODEL_SOURCE_RESPONSE_FAILED, "Gemini Web could not complete the request.")
_TIMEOUT = SourceTerminalFailure(504, "model_source_timeout", "Gemini Web exceeded the response deadline.")
_DENIED = SourceTerminalFailure(403, "gemini_access_changed", "Gemini Web access is no longer available.")


def _invalid_input() -> ClientPayloadError:
    return ClientPayloadError("This turn cannot continue the Gemini Web conversation.", code="gemini_web_invalid_turn")


def _label(value: str) -> bool:
    return type(value) is str and 0 < len(value) <= 1024 and value.isprintable() and value.strip() == value


@dataclass(frozen=True, slots=True, repr=False)
class GeminiWebScope:
    profile_number: int
    generation: bytes
    client_scope: bytes
    session_id: str
    public_model: str
    upstream_model: str

    def __post_init__(self) -> None:
        if (
            type(self.profile_number) is not int
            or not 1 <= self.profile_number <= 2147483647
            or any(type(v) is not bytes or not 0 < len(v) <= 1024 for v in (self.generation, self.client_scope))
            or not all(_label(v) for v in (self.session_id, self.public_model, self.upstream_model))
        ):
            raise _invalid_input()


@dataclass(frozen=True, slots=True, repr=False)
class WebPosition:
    chat_id: str
    reply_id: str
    candidate_id: str


@dataclass(frozen=True, slots=True, repr=False)
class WebPrompt:
    text: str
    previous: WebPosition | None


@dataclass(frozen=True, slots=True, repr=False)
class WebSnapshot:
    text: str
    position: WebPosition
    final: bool = False


class WebReplyStream(AsyncIterator[WebSnapshot], Protocol):
    def aclose(self) -> Awaitable[None]: ...


type _Source = Callable[[WebPrompt], WebReplyStream]
type _Authorize = Callable[[GeminiWebScope], Awaitable[bool]]
type _Send = Callable[[bytes], Awaitable[None]]


class _Rejected(Exception):
    def __init__(self, failure: SourceTerminalFailure) -> None:
        super().__init__(failure.code)
        self.failure = failure


@dataclass(frozen=True, slots=True, repr=False)
class _History:
    digest: bytes = b""
    count: int = 0
    size: int = 0

    def append(self, role: str, text: str) -> _History:
        if len(text) > _MAX_HISTORY_BYTES - self.size:
            raise _invalid_input()
        raw = text.encode()
        if len(raw) > _MAX_HISTORY_BYTES - self.size:
            raise _invalid_input()
        digest = sha256(self.digest + role.encode("ascii") + b"\0" + raw).digest()
        return _History(digest, self.count + 1, self.size + len(raw))

    def prepare(self, request: ResponsesRequest) -> tuple[str, _History]:
        items = request.replay_safety_input()
        if (
            not isinstance(items, list)
            or len(items) != self.count + 1
            or len(items) >= GEMINI_MAX_PARTS
            or request.tools
            or request.include
            or request.previous_response_id is not None
            or request.conversation is not None
        ):
            raise _invalid_input()
        options, _, index = gemini_request_options(request, items)
        if options or index:
            raise _invalid_input()
        history = _History()
        for i, item in enumerate(items):
            role = "assistant" if i % 2 else "user"
            if not is_json_mapping(item) or item.get("role") != role:
                raise _invalid_input()
            content = item.get("content")
            if isinstance(content, list) and len(content) > GEMINI_MAX_PARTS:
                raise _invalid_input()
            parts = message_parts(item, i)
            texts = [value for part in parts if isinstance(value := part.get("text"), str)]
            if len(texts) != len(parts) or sum(map(len, texts)) > _MAX_HISTORY_BYTES - history.size:
                raise _invalid_input()
            text = "".join(texts)
            if i == self.count and history != self:
                raise _invalid_input()
            try:
                history = history.append(role, text)
            except UnicodeEncodeError:
                raise _invalid_input() from None
        return text, history


@dataclass(slots=True, repr=False)
class _Reply:
    previous: WebPosition | None
    text: str = ""
    position: WebPosition | None = None
    final: bool = False
    count: int = 0
    size: int = 0

    def accept(self, snapshot: WebSnapshot) -> str:
        self.count += 1
        if (
            self.final
            or self.count > _MAX_SNAPSHOTS
            or type(snapshot) is not WebSnapshot
            or type(snapshot.text) is not str
            or type(snapshot.final) is not bool
            or type(snapshot.position) is not WebPosition
            or len(snapshot.text) > _MAX_SNAPSHOT_BYTES
        ):
            raise _Rejected(_INVALID)
        position = snapshot.position
        if (
            not all(_label(v) for v in (position.chat_id, position.reply_id, position.candidate_id))
            or self.position not in (None, position)
            or not snapshot.text.startswith(self.text)
            or (
                self.previous is not None
                and (
                    self.previous.chat_id != position.chat_id
                    or self.previous.reply_id == position.reply_id
                    or self.previous.candidate_id == position.candidate_id
                )
            )
        ):
            raise _Rejected(_INVALID)
        try:
            size = len(snapshot.text.encode())
        except UnicodeEncodeError:
            raise _Rejected(_INVALID) from None
        self.size += size
        if size > _MAX_SNAPSHOT_BYTES or self.size > _MAX_WIRE_BYTES:
            raise _Rejected(_INVALID)
        delta = snapshot.text[len(self.text) :]
        self.text, self.position, self.final = snapshot.text, position, snapshot.final
        return delta


class GeminiWebConversation:
    def __init__(
        self,
        scope: GeminiWebScope,
        source: _Source,
        authorize: _Authorize,
        *,
        clock: Clock = REAL_CLOCK,
        scheduler: Scheduler = REAL_SCHEDULER,
    ) -> None:
        self._scope = scope
        self._source = source
        self._authorize = authorize
        self._clock = clock
        self._scheduler = scheduler
        self._busy = False
        self._history = _History()
        self._position: WebPosition | None = None

    @asynccontextmanager
    async def _read(self, deadline: float, limit: float) -> AsyncGenerator[None, None]:
        remaining = deadline - self._clock.monotonic()
        if remaining <= 0:
            raise _Rejected(_TIMEOUT)
        try:
            async with self._scheduler.timeout(min(remaining, limit)):
                yield
        except TimeoutError:
            raise _Rejected(_TIMEOUT) from None
        except Exception:
            raise _Rejected(_FAILED) from None
        if self._clock.monotonic() >= deadline:
            raise _Rejected(_TIMEOUT)

    async def _check(self, deadline: float) -> None:
        async with self._read(deadline, SOURCE_CONNECT_DEADLINE_SECONDS):
            allowed = await self._authorize(self._scope)
        if allowed is not True:
            raise _Rejected(_DENIED)

    async def _close(self, source: WebReplyStream) -> bool:
        try:
            async with self._scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
                await source.aclose()
        except Exception:
            return False
        return True

    async def _exchange(
        self, prompt: WebPrompt, projector: GeminiTextProjector, write: _Send, deadline: float
    ) -> _Reply:
        await self._check(deadline)
        reply = _Reply(prompt.previous)
        idle = source_stream_idle_seconds()
        progress_deadline = self._clock.monotonic() + SOURCE_FIRST_FRAME_DEADLINE_SECONDS
        try:
            source = self._source(prompt)
        except Exception:
            raise _Rejected(_FAILED) from None
        try:
            while True:
                async with self._read(min(deadline, progress_deadline), idle):
                    try:
                        snapshot = await anext(source)
                    except StopAsyncIteration:
                        break
                delta = reply.accept(snapshot)
                if delta:
                    await projector.append(delta, write)
                    progress_deadline = self._clock.monotonic() + idle
        finally:
            closed, cancellation = await _await_result_deferring_cancellation(
                self._close(source), scheduler=self._scheduler
            )
            if cancellation is not None:
                raise cancellation
        if not closed:
            raise _Rejected(_FAILED)
        if not reply.final or reply.position is None:
            raise _Rejected(_TRUNCATED)
        if not reply.text.strip():
            raise _Rejected(_INVALID)
        return reply

    async def respond(
        self, scope: GeminiWebScope, request: ResponsesRequest, *, send: _Send | None = None
    ) -> SourceResponsesCompletion:
        if (
            self._busy
            or scope != self._scope
            or request.model != scope.public_model
            or bool(request.stream) != (send is not None)
        ):
            raise _invalid_input()
        text, pending = self._history.prepare(request)
        prompt = WebPrompt(text, self._position)
        projector = GeminiTextProjector(scope.public_model, SourceUsageHolder(), clock=self._clock)
        deadline = self._clock.monotonic() + _TOTAL_SECONDS

        async def write(frame: bytes) -> None:
            await self._check(deadline)
            if send is not None:
                async with self._scheduler.timeout(deadline - self._clock.monotonic()):
                    await send(frame)

        self._busy = True
        try:
            try:
                reply = await self._exchange(prompt, projector, write, deadline)
                if len(reply.text.encode()) > _MAX_HISTORY_BYTES - pending.size:
                    raise _Rejected(_INVALID)
                confirmed = pending.append("assistant", reply.text)
                result = await projector.complete(write)
            except _Rejected as exc:
                failure = exc.failure
            else:
                self._history, self._position = confirmed, reply.position
                return result
            frames = projector.fail(failure)
            if send is not None:
                async with self._scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
                    for frame in frames:
                        await send(frame)
            return projector.completion()
        finally:
            self._busy = False
