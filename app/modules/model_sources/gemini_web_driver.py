"""Adapt a prepared, caller-owned Gemini Web client to a text conversation."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from typing import Protocol

from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.utils.shared_future import wait_on_shared_future
from app.modules.model_sources.gemini_web_text import (
    GeminiWebConversation,
    GeminiWebScope,
    WebPosition,
    WebPrompt,
    WebSnapshot,
)


class _Model(Protocol):
    @property
    def model_id(self) -> str: ...

    @property
    def is_available(self) -> bool: ...


class _Status(Protocol):
    @property
    def name(self) -> str: ...


class _Output(Protocol):
    @property
    def chosen(self) -> int: ...

    @property
    def candidates(self) -> Sequence[object]: ...

    @property
    def metadata(self) -> Sequence[str | None]: ...

    @property
    def rcid(self) -> str: ...

    @property
    def text(self) -> str: ...

    @property
    def completion_status(self) -> int | None: ...

    @property
    def images(self) -> Sequence[object]: ...

    @property
    def videos(self) -> Sequence[object]: ...

    @property
    def media(self) -> Sequence[object]: ...

    @property
    def canvas_artifacts(self) -> Sequence[object]: ...

    @property
    def deep_research_plan(self) -> object | None: ...

    @property
    def deep_research_document(self) -> object | None: ...

    @property
    def task_progress(self) -> object | None: ...


class _Chat(Protocol):
    @property
    def geminiclient(self) -> GeminiWebClient: ...

    @property
    def model(self) -> str | _Model | None: ...

    @property
    def cid(self) -> str: ...

    @property
    def rid(self) -> str: ...

    @property
    def rcid(self) -> str: ...

    @property
    def last_output(self) -> _Output | None: ...

    def send_message_stream(self, prompt: str) -> AsyncGenerator[_Output, None]: ...


class GeminiWebClient(Protocol):
    @property
    def client(self) -> object | None: ...

    @property
    def account_status(self) -> _Status: ...

    def list_models(self) -> Sequence[_Model] | None: ...

    def resolve_model(self, name: str) -> _Model: ...

    def start_chat(self, *, model: str, cid: str, rid: str, rcid: str) -> _Chat: ...


def _available(client: GeminiWebClient, identifier: str) -> bool:
    models = client.list_models()
    if not models or len(models) > 1024:
        return False
    matches = [model for model in models if model.model_id == identifier]
    if len(matches) != 1 or matches[0].is_available is not True:
        return False
    resolved = client.resolve_model(identifier)
    return resolved.model_id == identifier and resolved.is_available is True


def _snapshot(output: _Output) -> WebSnapshot:
    if type(output.chosen) is not int or output.chosen != 0 or len(output.candidates) != 1:
        raise ValueError("Ambiguous Gemini Web response")
    status = output.completion_status
    if status is not None and (type(status) is not int or status not in (1, 2)):
        raise ValueError("Invalid Gemini Web completion status")
    if (
        output.images
        or output.media
        or output.videos
        or output.canvas_artifacts
        or output.deep_research_plan is not None
        or output.deep_research_document is not None
        or output.task_progress is not None
    ):
        raise ValueError("Expected Gemini Web text")
    metadata = output.metadata
    if not isinstance(metadata, (list, tuple)) or not 2 <= len(metadata) <= 10:
        raise ValueError("Missing Gemini Web position")
    cid, rid = metadata[:2]
    rcid = output.rcid
    if not isinstance(cid, str) or not isinstance(rid, str) or (len(metadata) > 2 and metadata[2] != rcid):
        raise ValueError("Inconsistent Gemini Web position")
    return WebSnapshot(output.text, WebPosition(cid, rid, rcid), final=status == 2)


class _DriverStream(AsyncIterator[WebSnapshot]):
    def __init__(self, client: GeminiWebClient, chat: _Chat, model: str, prompt: str, scheduler: Scheduler) -> None:
        self._chat = chat
        self._client = client
        self._model = model
        self._scheduler = scheduler
        self._stream = chat.send_message_stream(prompt)
        self._reading: asyncio.Task[_Output] | None = None
        self._last: WebSnapshot | None = None

    async def _pull(self) -> _Output:
        return await anext(self._stream)

    async def __anext__(self) -> WebSnapshot:
        self._reading = self._scheduler.create_task(self._pull(), name="gemini-web-read")
        try:
            output = await wait_on_shared_future(self._reading)
        finally:
            if self._reading.done():
                self._reading = None
        self._last = _snapshot(output)
        return self._last

    async def aclose(self) -> None:
        if self._reading is not None:
            self._reading.cancel()
            await asyncio.gather(self._reading, return_exceptions=True)
        await self._stream.aclose()
        chat = self._chat
        if (
            self._last is not None
            and self._last.final
            and (
                chat.geminiclient is not self._client
                or chat.model != self._model
                or chat.last_output is None
                or self._last.position != WebPosition(chat.cid, chat.rid, chat.rcid)
                or self._last != _snapshot(chat.last_output)
            )
        ):
            raise ValueError("Gemini Web final reply changed")


def gemini_web_conversation(
    scope: GeminiWebScope,
    client: GeminiWebClient,
    authorize: Callable[[GeminiWebScope, GeminiWebClient], Awaitable[bool]],
    *,
    clock: Clock = REAL_CLOCK,
    scheduler: Scheduler = REAL_SCHEDULER,
) -> GeminiWebConversation:
    transport = client.client
    model = scope.upstream_model

    async def current(requested: GeminiWebScope) -> bool:
        return (
            requested == scope
            and transport is not None
            and await authorize(requested, client) is True
            and client.client is transport
            and client.account_status.name == "AVAILABLE"
            and _available(client, model)
        )

    def source(prompt: WebPrompt) -> _DriverStream:
        start = prompt.previous or WebPosition("", "", "")
        chat = client.start_chat(model=model, cid=start.chat_id, rid=start.reply_id, rcid=start.candidate_id)
        if (
            chat.geminiclient is not client
            or chat.model != model
            or chat.last_output is not None
            or WebPosition(chat.cid, chat.rid, chat.rcid) != start
        ):
            raise ValueError("Unexpected Gemini Web chat")
        return _DriverStream(client, chat, model, prompt.text, scheduler)

    return GeminiWebConversation(scope, source, current, clock=clock, scheduler=scheduler)
