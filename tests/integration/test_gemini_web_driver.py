from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.utils.sse import parse_sse_data_json
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_web_driver import GeminiWebClient, gemini_web_conversation
from app.modules.model_sources.gemini_web_text import GeminiWebScope
from tests.simulation.virtual_time import VirtualClock, VirtualScheduler

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_SCOPE = GeminiWebScope(17, b"generation", b"client", "session", "gemini/web", "private-model")
_FIRST = ("private-chat", "private-r1", "private-choice1")
_SECOND = ("private-chat", "private-r2", "private-choice2")


def _request(*texts: str, stream: bool = True) -> ResponsesRequest:
    return ResponsesRequest.model_validate(
        {
            "model": _SCOPE.public_model,
            "instructions": "",
            "input": [{"role": "assistant" if i % 2 else "user", "content": text} for i, text in enumerate(texts)],
            "stream": stream,
        }
    )


@dataclass
class Output:
    text: str
    completion_status: int | None = 2
    metadata: list[str] = field(default_factory=lambda: list(_FIRST[:2]))
    rcid: str = _FIRST[2]
    chosen: int = 0
    candidates: list[object] = field(default_factory=lambda: [object()])
    images: list[object] = field(default_factory=list)
    media: list[object] = field(default_factory=list)
    videos: list[object] = field(default_factory=list)
    canvas_artifacts: list[object] = field(default_factory=list)
    deep_research_plan: object | None = None
    deep_research_document: object | None = None
    task_progress: object | None = None
    thoughts: str = "private-thoughts"
    text_delta: str = "private-raw-delta"


class Chat:
    def __init__(self, client: Client, model: str, cid: str, rid: str, rcid: str):
        self.geminiclient = client
        self.model = model
        self.cid, self.rid, self.rcid = cid, rid, rcid
        self.last_output: Output | None = None

    async def send_message_stream(self, prompt: str) -> AsyncGenerator[Output, None]:
        client = self.geminiclient
        client.requests.append((prompt, self.model, (self.cid, self.rid, self.rcid)))
        try:
            if client.wait_read is not None:
                client.wait_read.set()
                await asyncio.Event().wait()
            for result in client.results:
                if isinstance(result, Exception):
                    raise result
                yield result
                self.last_output = result
                self.cid, self.rid = result.metadata[:2]
                self.rcid = result.rcid
            if client.late_change == "position":
                self.rid = "private-replacement"
            elif client.late_change == "model":
                client.models.clear()
            elif client.late_change == "text" and self.last_output:
                self.last_output.text = "private-replacement"
            elif client.late_change == "missing":
                self.last_output = None
            elif client.late_change == "transport":
                client.client = object()
        finally:
            if client.closing is not None:
                client.closing.set()
                await client.release.wait()
            client.closed += 1


class Client:
    def __init__(self) -> None:
        self.client: object | None = object()
        self.account_status = SimpleNamespace(name="AVAILABLE")
        self.models = [SimpleNamespace(model_id=_SCOPE.upstream_model, is_available=True)]
        self.resolved = self.models[0]
        self.chats: list[Chat] = []
        self.requests: list[tuple[str, str, tuple[str, str, str]]] = []
        self.results: list[Output | Exception] = [Output("first")]
        self.events: list[dict[str, Any]] = []
        self.late_change = ""
        self.closed = 0
        self.closing: asyncio.Event | None = None
        self.wait_read: asyncio.Event | None = None
        self.release = asyncio.Event()
        self.allowed = True
        self.fail_open = False

    def list_models(self) -> list[SimpleNamespace]:
        return self.models

    def resolve_model(self, name: str) -> SimpleNamespace:
        assert name == _SCOPE.upstream_model
        return self.resolved

    def start_chat(self, *, model: str, cid: str, rid: str, rcid: str) -> Chat:
        if self.fail_open:
            raise RuntimeError("private-open")
        chat = Chat(self, model, cid, rid, rcid)
        self.chats.append(chat)
        return chat

    async def authorize(self, scope: GeminiWebScope, client: GeminiWebClient) -> bool:
        return self.allowed and scope == _SCOPE and client is self

    async def write(self, frame: bytes) -> None:
        assert b"private-" not in frame
        data = parse_sse_data_json(frame.decode())
        assert data
        self.events.append(data)


async def test_realistic_snapshots_and_detached_continuation() -> None:
    client = Client()
    conversation = gemini_web_conversation(_SCOPE, client, client.authorize)
    client.results = [Output("", None), Output("А", 1), Output("А", 1), Output("А & Б 🌊")]
    result = await conversation.respond(_SCOPE, _request("one"), send=client.write)
    assert result.payload == client.events[-1]["response"] and result.usage is None
    assert [event["delta"] for event in client.events if "delta" in event] == ["А", " & Б 🌊"]
    assert client.events[-1]["type"] == "response.completed" and client.closed == 1
    chat = client.chats[0]
    assert chat.last_output is not None
    chat.last_output.metadata[1] = chat.rid = "private-edited"
    client.results = [Output("second", metadata=list(_SECOND[:2]), rcid=_SECOND[2])]
    await conversation.respond(_SCOPE, _request("one", "А & Б 🌊", "two", stream=False))
    assert client.requests == [("one", _SCOPE.upstream_model, ("", "", "")), ("two", _SCOPE.upstream_model, _FIRST)]
    assert client.closed == 2 and client.chats[1] is not chat


@pytest.mark.parametrize(
    "reason",
    ["unauthorized", "offline", "guest", "missing", "disabled", "alias", "ambiguous", "resolved", "unavailable"],
)
async def test_binding_and_exact_inventory_before_start(reason: str) -> None:
    c = Client()
    if reason == "unauthorized":
        c.allowed = False
    elif reason == "offline":
        c.client = None
    elif reason == "guest":
        c.account_status.name = "UNAUTHENTICATED"
    elif reason == "missing":
        c.models.clear()
    elif reason == "disabled":
        c.models[0].is_available = False
    elif reason == "alias":
        c.models[0].model_id = "other"
    elif reason == "ambiguous":
        c.models.append(c.models[0])
    elif reason == "resolved":
        c.resolved = SimpleNamespace(model_id="other", is_available=True)
    else:
        c.resolved = SimpleNamespace(model_id=_SCOPE.upstream_model, is_available=False)
    chat = gemini_web_conversation(_SCOPE, c, c.authorize)
    with pytest.raises(ModelSourceForwardingError):
        await chat.respond(_SCOPE, _request("one"), send=c.write)
    assert not c.chats and not c.requests and c.events[-1]["type"] == "response.failed"


@pytest.mark.parametrize(
    "bad",
    [
        Output("private-ambiguous", candidates=[object(), object()]),
        Output("private-empty", candidates=[]),
        Output("private-choice", chosen=1),
        Output("private-unknown-status", 3),
        Output("private-bool", True),
        Output("private-id", metadata=["private-chat"]),
        Output("private-wrong-id", metadata=[*_FIRST[:2], "private-other"]),
        Output("private-image", images=[object()]),
        Output("private-video", videos=[object()]),
        Output("private-media", media=[object()]),
        Output("private-card", canvas_artifacts=[object()]),
        Output("private-research", deep_research_document=object()),
        Output("private-progress", task_progress=object()),
        Output("partial", 1),
        Output("unknown", None),
        RuntimeError("private-source"),
    ],
)
async def test_unsuitable_reply_is_sanitized_and_released(bad: Output | Exception) -> None:
    client = Client()
    chat = gemini_web_conversation(_SCOPE, client, client.authorize)
    client.results = [bad]
    with pytest.raises(ModelSourceForwardingError) as error:
        await chat.respond(_SCOPE, _request("one"), send=client.write)
    assert "private-" not in str(error.value) and client.closed == 1
    assert [e["type"] for e in client.events if e["type"] in ("response.completed", "response.failed")] == [
        "response.failed"
    ]


@pytest.mark.parametrize(
    "fault", ["position", "text", "model", "transport", "missing", "late", "start", "second_final"]
)
async def test_final_chat_must_match_and_retries_use_the_confirmed_position(fault: str) -> None:
    client = Client()
    transport = client.client
    chat = gemini_web_conversation(_SCOPE, client, client.authorize)
    await chat.respond(_SCOPE, _request("one", stream=False))
    second = Output("second", metadata=list(_SECOND[:2]), rcid=_SECOND[2])
    client.results = [replace(second)]
    client.fail_open = fault == "start"
    client.late_change = fault
    if fault == "late":
        client.results.append(RuntimeError("private-final"))
    if fault == "second_final":
        client.results.append(second)
    with pytest.raises(ModelSourceForwardingError):
        await chat.respond(_SCOPE, _request("one", "first", "two"), send=client.write)
    assert client.events[-1]["type"] == "response.failed"
    assert client.closed == (1 if fault == "start" else 2)
    client.fail_open = False
    client.late_change = ""
    client.models = [client.resolved]
    client.client = transport
    client.results = [second]
    await chat.respond(_SCOPE, _request("one", "first", "retry", stream=False))
    assert client.requests[-1] == ("retry", _SCOPE.upstream_model, _FIRST)


async def test_cancel_during_explicit_close_waits_and_preserves_prior_turn() -> None:
    c = Client()
    chat = gemini_web_conversation(_SCOPE, c, c.authorize)
    await chat.respond(_SCOPE, _request("one", stream=False))
    c.closing = asyncio.Event()
    c.results = [Output("two", metadata=list(_SECOND[:2]), rcid=_SECOND[2])]

    async def disconnect(frame: bytes) -> None:
        await c.write(frame)
        raise BrokenPipeError()

    task = asyncio.create_task(chat.respond(_SCOPE, _request("one", "first", "abort"), send=disconnect))
    try:
        async with asyncio.timeout(3):
            await c.closing.wait()
        task.cancel()
        with pytest.raises(ClientPayloadError):
            await chat.respond(_SCOPE, _request("one", "first", "concurrent", stream=False))
    finally:
        c.release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert c.closed == 2 and len(c.requests) == 2
    await chat.respond(_SCOPE, _request("one", "first", "retry", stream=False))
    assert c.requests[-1][-1] == _FIRST


@pytest.mark.parametrize("during_read", [False, True])
async def test_timeout_during_driver_cleanup(during_read: bool) -> None:
    c = Client()
    clock = VirtualClock()
    scheduler = VirtualScheduler(clock)
    chat = gemini_web_conversation(_SCOPE, c, c.authorize, clock=clock, scheduler=scheduler)
    c.closing = asyncio.Event()
    c.results = [Output("private-invalid", chosen=1)]
    if during_read:
        c.wait_read = asyncio.Event()
    task = asyncio.create_task(chat.respond(_SCOPE, _request("one"), send=c.write))
    try:
        async with asyncio.timeout(3):
            if c.wait_read is not None:
                await c.wait_read.wait()
                await scheduler.advance(30)
            await c.closing.wait()
        await scheduler.advance(11)
        assert task.done()
        with pytest.raises(ModelSourceForwardingError) as caught:
            await task
        assert caught.value.status_code == (504 if during_read else 502)
    finally:
        c.release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert c.events[-1]["type"] == "response.failed" and not scheduler.pending_timers
    assert not scheduler.owned_tasks
    c.wait_read = None
    c.results = [Output("new")]
    await chat.respond(_SCOPE, _request("retry", stream=False))
    assert c.requests[-1][-1] == ("", "", "")
