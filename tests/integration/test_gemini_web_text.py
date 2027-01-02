from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import replace
from typing import Any

import pytest

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesRequest
from app.core.openai.v1_requests import V1ResponsesRequest
from app.core.utils.sse import parse_sse_data_json
from app.modules.model_sources import gemini_web_text as web
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from tests.simulation.virtual_time import VirtualClock, VirtualScheduler

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_SCOPE = web.GeminiWebScope(
    17, b"private-generation", b"private-client", "private-session", "gemini/web", "private-model"
)
_FIRST = web.WebPosition("private-chat", "private-r1", "private-choice-1")
_NEXT = web.WebPosition("private-chat", "private-r2", "private-choice-2")


def _request(*items: Any, **options: Any) -> ResponsesRequest:
    messages = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": item} if isinstance(item, str) else item
        for i, item in enumerate(items)
    ]
    body = {"model": _SCOPE.public_model, "input": messages, "instructions": "", "stream": True}
    return ResponsesRequest.model_validate(body | options)


class Source:
    def __init__(self) -> None:
        self.calls: list[web.WebPrompt] = []
        self.closed = 0
        self.allowed = True
        self.output: list[web.WebSnapshot | Exception] = [web.WebSnapshot("first", _FIRST, final=True)]
        self.sent: list[dict[str, Any]] = []
        self.chat = web.GeminiWebConversation(_SCOPE, self.open, self.authorize)

    async def authorize(self, scope: web.GeminiWebScope) -> bool:
        assert scope == _SCOPE
        return self.allowed

    async def open(self, prompt: web.WebPrompt) -> AsyncGenerator[web.WebSnapshot, None]:
        self.calls.append(prompt)
        try:
            for item in self.output:
                if isinstance(item, Exception):
                    raise item
                yield item
        finally:
            self.closed += 1

    async def send(self, frame: bytes) -> None:
        assert b"private-" not in frame
        data = parse_sse_data_json(frame.decode())
        assert data
        self.sent.append(data)

    async def first(self) -> dict[str, Any]:
        result = await self.chat.respond(_SCOPE, _request("question", stream=False))
        assert result.usage is None and self.closed == 1
        self.output = [web.WebSnapshot("second", _NEXT, final=True)]
        return result.payload


async def test_progressive_stream_replays_its_own_output_without_sending_the_past() -> None:
    src = Source()
    src.output = [web.WebSnapshot(text, _FIRST) for text in ("", "При", "При", "Привет &")]
    src.output.append(web.WebSnapshot("Привет & 🌊", _FIRST, final=True))
    result = await src.chat.respond(_SCOPE, _request("question", metadata={"trace": "private-trace"}), send=src.send)
    events = src.sent
    assert [event["sequence_number"] for event in events] == list(range(len(events)))
    assert events[0]["type"] == "response.created" and events[-1]["type"] == "response.completed"
    assert result.payload == events[-1]["response"] and result.usage is result.payload["usage"] is None
    assert result.payload["model"] == "gemini/web"
    (item,) = events[-1]["response"]["output"]
    deltas = [event for event in events if event["type"] == "response.output_text.delta"]
    assert [event["delta"] for event in deltas] == ["При", "вет &", " 🌊"]
    assert {event["item_id"] for event in deltas} == {item["id"]}
    assert item["content"][0]["text"] == "Привет & 🌊"
    assert src.calls == [web.WebPrompt("question", None)]
    src.output = [web.WebSnapshot("second", _NEXT, final=True)]
    result = await src.chat.respond(_SCOPE, _request("question", item, "follow up", stream=False))
    assert src.calls[-1] == web.WebPrompt("follow up", _FIRST) and src.closed == 2
    assert result.payload["status"] == "completed" and result.payload["usage"] is None
    assert all("private-" not in repr(x) for x in (_SCOPE, _FIRST, src.calls[-1], src.output[-1]))


@pytest.mark.parametrize(
    "fault",
    [
        [],
        [web.WebSnapshot("partial", _NEXT)],
        [web.WebSnapshot("Цена 12", _NEXT), web.WebSnapshot("Цена 13", _NEXT, final=True)],
        [web.WebSnapshot("phrase", _NEXT), web.WebSnapshot("ph", _NEXT, final=True)],
        [web.WebSnapshot("A &a", _NEXT), web.WebSnapshot("A & B", _NEXT, final=True)],
        [web.WebSnapshot("ok", _NEXT, final=True), RuntimeError("private-late")],
        [web.WebSnapshot("ok", _NEXT, final=True), web.WebSnapshot("more", _NEXT)],
        [web.WebSnapshot("ok", _NEXT), web.WebSnapshot("okay", replace(_NEXT, candidate_id="changed"), final=True)],
        [web.WebSnapshot("wrong", replace(_NEXT, chat_id="other"), final=True)],
        [web.WebSnapshot("stale", _FIRST, final=True)],
        [web.WebSnapshot("", _NEXT, final=True)],
        [web.WebSnapshot("\ud800", _NEXT, final=True)],
        [web.WebSnapshot("hello", replace(_NEXT, reply_id=""), final=True)],
        [web.WebSnapshot("hello", _NEXT, final=1)],  # ty: ignore[invalid-argument-type]
        [None],
    ],
)
async def test_failure_after_prior_success_is_single_private_and_recoverable(fault: list[Any]) -> None:
    src = Source()
    await src.first()
    src.output = fault
    req = _request("question", "first", "again")
    with pytest.raises(ModelSourceForwardingError) as error:
        await src.chat.respond(_SCOPE, req, send=src.send)
    assert src.closed == len(src.calls) == 2
    assert [e["sequence_number"] for e in src.sent] == list(range(len(src.sent)))
    assert [e["type"] for e in src.sent if e["type"] in ("response.completed", "response.failed")] == [
        "response.failed"
    ]
    assert error.value.payload["error"] == src.sent[-1]["response"]["error"]
    assert "private-" not in str(error.value) and not src.sent[-1]["response"]["output"]
    src.output = [web.WebSnapshot("second", _NEXT, final=True)]
    await src.chat.respond(_SCOPE, _request("question", "first", "again", stream=False))
    assert src.calls[1:] == [web.WebPrompt("again", _FIRST)] * 2


@pytest.mark.parametrize(
    "change",
    [
        {"profile_number": 18},
        {"generation": b"changed"},
        {"client_scope": b"changed"},
        {"session_id": "changed"},
        {"public_model": "changed"},
        {"upstream_model": "changed"},
    ],
)
async def test_different_scope_cannot_reuse_a_chat(change: dict[str, Any]) -> None:
    src = Source()
    await src.first()
    with pytest.raises(ClientPayloadError):
        await src.chat.respond(replace(_SCOPE, **change), _request("question", "first", "new"), send=src.send)
    assert len(src.calls) == 1 and not src.sent


async def test_invalid_history_or_unsupported_options_never_open_the_source() -> None:
    src = Source()
    await src.first()
    history = ("question", "first", "follow up")
    for request in (
        _request("follow up"),
        _request("changed", "first", "follow up"),
        _request("question", "other", "follow up"),
        _request("question", "first"),
        _request("question", "first", {"role": "user", "content": [{"type": "input_image", "image_url": "private-x"}]}),
        _request(*history, instructions="private-system"),
        _request(*history, tools=[{"type": "function", "name": "private-tool"}]),
        _request(*history, model="other"),
        _request(*history, temperature=0.5),
        _request(*history, previous_response_id="private-foreign"),
    ):
        with pytest.raises(ClientPayloadError) as error:
            await src.chat.respond(_SCOPE, request, send=src.send)
        assert "private-" not in str(error.value)
    assert len(src.calls) == 1 and not src.sent


@pytest.mark.parametrize("when", ["start", "before_text", "during_open", "eof", "before_terminal", "cleanup"])
async def test_access_loss_or_failed_close_cannot_advance_history(when: str) -> None:
    src = Source()

    async def source(prompt: web.WebPrompt) -> AsyncGenerator[web.WebSnapshot, None]:
        try:
            if when == "before_text":
                src.allowed = False
            yield web.WebSnapshot("new", _FIRST, final=True)
            if when == "eof":
                src.allowed = False
        finally:
            src.closed += 1
            if when == "cleanup":
                raise RuntimeError("private-close")

    async def send(frame: bytes) -> None:
        await src.send(frame)
        if (when, src.sent[-1]["type"]) in {
            ("before_terminal", "response.output_item.done"),
            ("during_open", "response.content_part.added"),
        }:
            src.allowed = False

    src.allowed = when != "start"
    chat = web.GeminiWebConversation(_SCOPE, source, src.authorize)
    with pytest.raises(ModelSourceForwardingError) as error:
        await chat.respond(_SCOPE, _request("question"), send=send)
    assert src.closed == (0 if when == "start" else 1)
    assert src.sent[-1]["type"] == "response.failed" and "private-" not in str(error.value)
    assert [e["sequence_number"] for e in src.sent] == list(range(len(src.sent)))
    if when in ("start", "before_text", "during_open"):
        assert not any(e["type"] == "response.output_text.delta" for e in src.sent)
    src.allowed = True
    with pytest.raises(ClientPayloadError):
        await chat.respond(_SCOPE, _request("question", "new", "more"), send=send)


@pytest.mark.parametrize("stop", ["response.created", "response.output_text.delta", "response.completed"])
async def test_client_disconnect_during_delivery_rolls_back_and_releases(stop: str) -> None:
    src = Source()
    await src.first()

    async def stop_here(frame: bytes) -> None:
        await src.send(frame)
        if src.sent[-1]["type"] == stop:
            raise BrokenPipeError()

    with pytest.raises(BrokenPipeError):
        await src.chat.respond(_SCOPE, _request("question", "first", "again"), send=stop_here)
    assert src.closed == 2 and src.sent[-1]["type"] == stop
    await src.chat.respond(_SCOPE, _request("question", "first", "again", stream=False))
    assert src.calls[-1].previous == _FIRST


async def test_competing_turn_and_cancellation_during_read_release_one_source() -> None:
    src = Source()
    reading, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def source(prompt: web.WebPrompt) -> AsyncGenerator[web.WebSnapshot, None]:
        src.calls.append(prompt)
        if len(src.calls) == 1:
            try:
                yield web.WebSnapshot("При", _FIRST)
                reading.set()
                await asyncio.Event().wait()
            finally:
                closing.set()
                await release.wait()
                src.closed += 1
        else:
            yield web.WebSnapshot("next", _FIRST, final=True)

    chat = web.GeminiWebConversation(_SCOPE, source, src.authorize)
    task = asyncio.create_task(chat.respond(_SCOPE, _request("question"), send=src.send))
    try:
        await reading.wait()
        assert src.sent[-1]["delta"] == "При"
        with pytest.raises(ClientPayloadError):
            await chat.respond(_SCOPE, _request("competing"), send=src.send)
        assert len(src.calls) == 1
        task.cancel()
        await closing.wait()
    finally:
        release.set()
        if not closing.is_set():
            task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert src.closed == 1
    await chat.respond(_SCOPE, _request("new", stream=False))
    assert src.calls[-1].previous is None


async def test_idle_deadline_without_wall_clock_waits() -> None:
    clock = VirtualClock()
    scheduler = VirtualScheduler(clock)
    started = asyncio.Event()
    src = Source()

    async def source(prompt: web.WebPrompt) -> AsyncGenerator[web.WebSnapshot, None]:
        try:
            started.set()
            await asyncio.Event().wait()
            yield web.WebSnapshot("late", _FIRST, final=True)
        finally:
            src.closed += 1

    chat = web.GeminiWebConversation(_SCOPE, source, src.authorize, clock=clock, scheduler=scheduler)
    task = asyncio.create_task(chat.respond(_SCOPE, _request("question"), send=src.send))
    try:
        await started.wait()
        await scheduler.advance(31)
        with pytest.raises(ModelSourceForwardingError) as caught:
            await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert caught.value.status_code == 504 and src.closed == 1
    assert src.sent[-1]["type"] == "response.failed" and not scheduler.pending_timers


async def test_v1_can_continue_a_buffered_native_turn_and_return_to_native() -> None:
    src = Source()
    await src.first()
    request = V1ResponsesRequest.model_validate(
        {
            "model": _SCOPE.public_model,
            "stream": True,
            "messages": [
                {"role": "user", "content": "question"},
                {"role": "assistant", "content": "first"},
                {"role": "user", "content": [{"type": "text", "text": "one "}, {"type": "text", "text": "two"}]},
            ],
        }
    ).to_responses_request()
    result = await src.chat.respond(_SCOPE, request, send=src.send)
    assert src.calls[-1] == web.WebPrompt("one two", _FIRST)
    assert src.sent[-1]["response"] == result.payload
    src.output = [web.WebSnapshot("third", web.WebPosition(_NEXT.chat_id, "r3", "rc3"), final=True)]
    await src.chat.respond(_SCOPE, _request("question", "first", "one two", "second", "next", stream=False))
    assert src.calls[-1] == web.WebPrompt("next", _NEXT)


async def test_stalled_client_releases_the_turn_and_does_not_confirm_it(monkeypatch) -> None:
    clock = VirtualClock()
    scheduler = VirtualScheduler(clock)
    src = Source()
    monkeypatch.setattr(web, "_TOTAL_SECONDS", 2)
    blocked = asyncio.Event()

    async def send(frame: bytes) -> None:
        await src.send(frame)
        if src.sent[-1]["type"] == "response.completed":
            blocked.set()
            await asyncio.Event().wait()

    chat = web.GeminiWebConversation(_SCOPE, src.open, src.authorize, clock=clock, scheduler=scheduler)
    task = asyncio.create_task(chat.respond(_SCOPE, _request("question"), send=send))
    try:
        await blocked.wait()
        await scheduler.advance(3)
        with pytest.raises(TimeoutError):
            await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert src.closed == 1 and not scheduler.pending_timers
    await chat.respond(_SCOPE, _request("question", stream=False))
    assert src.calls[-1].previous is None


@pytest.mark.parametrize("bound", ["_MAX_SNAPSHOTS", "_MAX_SNAPSHOT_BYTES", "_MAX_WIRE_BYTES", "_TOTAL_SECONDS"])
async def test_repeated_frames_cannot_bypass_turn_limits(monkeypatch, bound: str) -> None:
    src = Source()
    clock = VirtualClock()
    monkeypatch.setattr(web, bound, 3)

    async def source(prompt: web.WebPrompt) -> AsyncGenerator[web.WebSnapshot, None]:
        try:
            for _ in range(5):
                clock.advance(1)
                yield web.WebSnapshot("Яя", _FIRST)
            yield web.WebSnapshot("Яя", _FIRST, final=True)
        finally:
            src.closed += 1

    chat = web.GeminiWebConversation(_SCOPE, source, src.authorize, clock=clock)
    with pytest.raises(ModelSourceForwardingError):
        await chat.respond(_SCOPE, _request("ask"), send=src.send)
    assert src.closed == 1 and src.sent[-1]["type"] == "response.failed"
