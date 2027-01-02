from __future__ import annotations

import asyncio
from base64 import b64decode, b64encode
from collections.abc import AsyncGenerator
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image, ImageDraw

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.images import V1ImageResponse
from app.core.utils.sse import parse_sse_data_json
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_web_text import GeminiWebScope
from app.modules.proxy import gemini_web_images as web
from app.modules.proxy.gemini_output import GeminiImageRequest
from app.modules.proxy.gemini_raster import matches_image_probe
from tests.integration.test_gemini_web_driver import Client, Output
from tests.simulation.virtual_time import VirtualClock, VirtualScheduler

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_SCOPE = GeminiWebScope(17, b"generation", b"client", "session", "gemini/web", "private-model")
_URL = "https://lh3.googleusercontent.com/private-generated"


def _sample(fmt: str, color: str) -> bytes:
    with Image.new("RGB", (128, 128), "white") as image, BytesIO() as data:
        ImageDraw.Draw(image).rectangle((32, 32, 95, 95), fill=color)
        image.save(data, format=fmt)
        return data.getvalue()


def _request(edit: bool, stream: bool, fmt: str = "PNG") -> GeminiImageRequest:
    original = b64encode(_sample(fmt, "red")).decode()
    return GeminiImageRequest(
        _SCOPE.public_model,
        "edit" if edit else "generation",
        "private-prompt",
        f"data:image/{fmt.lower()};base64,{original}" if edit else None,
        stream,
    )


class Images(Client):
    def __init__(self) -> None:
        super().__init__()
        self.available_media_tools = ["image"]
        self.calls: list[tuple[str, str, str, list[bytes] | None]] = []
        self.reads = 0
        self.media_closed = 0
        self.settled: list[str] = []
        self.sent: list[str] = []
        self.operation: str = "generation"
        self.raw = _sample("PNG", "red")
        self.fault = ""
        self.blocked = asyncio.Event()
        self.permitted = True

    async def generate_content_stream(
        self, prompt: str, *, model: str, tool: str, files: list[bytes] | None, chat: Any
    ) -> AsyncGenerator[Any, None]:
        self.calls.append((prompt, model, tool, files))
        assert (chat.cid, chat.rid, chat.rcid) == ("", "", "")
        output = Output("private-caption")
        chat.cid, chat.rid = output.metadata
        chat.rcid = output.rcid
        image = SimpleNamespace(
            client_ref=self,
            client=self.client,
            cid=chat.cid,
            rid=chat.rid,
            rcid=chat.rcid,
            image_id="private-id",
            url=_URL,
        )
        candidate = SimpleNamespace(generated_images=[image], web_images=[], rcid=chat.rcid)
        output.candidates = [candidate]
        output.images = [image]
        try:
            if self.fault == "stall":
                self.blocked.set()
                await asyncio.Event().wait()
            yield replace(output, completion_status=1)
            if self.fault == "cut":
                return
            if self.fault == "old":
                image.rid = "private-stale"
            elif self.fault == "foreign":
                image.client_ref = object()
            elif self.fault == "other_session":
                image.client = object()
            elif self.fault == "search":
                candidate.generated_images = []
                candidate.web_images = [image]
            elif self.fault == "mixed":
                candidate.web_images = [object()]
            elif self.fault == "multiple":
                candidate.generated_images.append(image)
            elif self.fault == "multiple_candidates":
                output.candidates.append(candidate)
            elif self.fault == "bad_status":
                output.completion_status = True
            elif self.fault == "other_turn":
                output.metadata = ["private-other", chat.rid]
                image.cid = chat.cid = "private-other"
            elif self.fault == "host":
                image.url = "https://lh3.googleusercontent.com.invalid/private"
            elif self.fault == "other_media":
                output.videos = [object()]
            yield output
            chat.last_output = output
            if self.fault == "late":
                raise RuntimeError("private-late")
            if self.fault == "repeat":
                yield output
            if self.fault == "changed":
                image.url = _URL + "-replacement"
            if self.fault == "revoke":
                self.permitted = False
            if self.fault == "rotated":
                self.client = object()
        finally:
            self.closed += 1

    async def access(self, scope, client, operation):
        return scope == _SCOPE and client is self and self.permitted and operation == self.operation

    async def media(self, scope, ref) -> AsyncGenerator[bytes, None]:
        self.reads += 1
        assert self.closed == 1 and scope == _SCOPE and ref.url == _URL and "private-" not in repr(ref)
        try:
            yield self.raw[:7]
            if self.fault == "cancel":
                self.blocked.set()
                await asyncio.Event().wait()
            yield self.raw[7:]
            if self.fault == "read_error":
                raise RuntimeError("private-download")
            if self.fault == "media_revoked":
                self.permitted = False
        finally:
            self.media_closed += 1

    async def confirm(self, scope, operation):
        assert scope == _SCOPE and operation == self.operation
        self.settled.append(operation)
        if self.fault == "after_settle":
            self.permitted = False
        return self.fault != "settlement"

    async def send(self, frame: str) -> None:
        assert self.closed == self.media_closed == 1 and self.settled == [self.operation]
        self.sent.append(frame)

    async def run(self, req: GeminiImageRequest, **kwargs: Any):
        return await web.deliver_gemini_web_image(
            _SCOPE,
            self,
            req,
            authorize=self.access,
            read_media=self.media,
            confirm_unmetered=self.confirm,
            send=self.send if req.stream else None,
            **kwargs,
        )


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("edit", [False, True])
async def test_one_file_after_close_and_confirm(fmt, stream, edit, caplog):
    client = Images()
    req = _request(edit, stream, fmt)
    client.operation = req.operation
    client.raw = _sample(fmt, "blue" if edit else "red")
    response = await client.run(req)
    assert client.calls == [(req.prompt, _SCOPE.upstream_model, "image", [_sample(fmt, "red")] if edit else None)]
    assert len(client.chats) == client.reads == client.closed == client.media_closed == 1
    assert client.settled == [req.operation]
    if stream:
        assert response is None
        event, end = client.sent
        assert end == "data: [DONE]\n\n" and "private-" not in event
        body = parse_sse_data_json(event)
        assert body is not None and body["type"] == ("image_edit.completed" if edit else "image_generation.completed")
        assert "usage" not in body and body["output_format"] == fmt.lower() and body["size"] == "128x128"
        encoded = body["b64_json"]
    else:
        assert isinstance(response, V1ImageResponse) and not client.sent
        assert response.output_format == fmt.lower() and response.usage is None and len(response.data) == 1
        assert "private-" not in response.model_dump_json()
        encoded = response.data[0].b64_json
    assert isinstance(encoded, str) and b64decode(encoded, validate=True) == client.raw
    assert await matches_image_probe(encoded, edit=edit)
    assert "private-" not in caplog.text and encoded not in caplog.text


@pytest.mark.parametrize(
    "fault",
    [
        "cut",
        "late",
        "repeat",
        "changed",
        "old",
        "foreign",
        "other_session",
        "search",
        "mixed",
        "multiple",
        "multiple_candidates",
        "bad_status",
        "other_turn",
        "other_media",
        "host",
        "revoke",
        "rotated",
    ],
)
async def test_unconfirmed_reply_never_reads_media(fault, caplog):
    client = Images()
    client.fault = fault
    with pytest.raises(ModelSourceForwardingError) as caught:
        await client.run(_request(False, True))
    assert client.closed == len(client.calls) == 1 and client.reads == 0
    assert not client.sent and not client.settled
    assert "private-" not in str(caught.value) + caplog.text


@pytest.mark.parametrize(
    "fault",
    ["corrupt", "empty", "html", "oversized", "unchanged", "read_error", "media_revoked", "settlement", "after_settle"],
)
async def test_no_image_on_failed_read_or_delivery(fault, monkeypatch, caplog):
    client = Images()
    client.operation = "edit"
    client.fault = fault
    if fault == "oversized":
        monkeypatch.setattr(web, "_MAX_MEDIA_BYTES", 10)
    client.raw = {"corrupt": client.raw[:-12], "empty": b"", "html": b"private-html", "unchanged": client.raw}.get(
        fault, _sample("PNG", "blue")
    )
    with pytest.raises(ModelSourceForwardingError) as caught:
        await client.run(_request(True, True))
    assert client.reads == client.closed == client.media_closed == len(client.calls) == 1
    assert not client.sent and len(client.settled) == int(fault in ("settlement", "after_settle"))
    assert "private-" not in str(caught.value) + caplog.text and "b64_json" not in str(caught.value)


@pytest.mark.parametrize("reason", ["operation", "disabled", "tool", "denied", "model", "mime", "corrupt", "invalid"])
async def test_reject_before_start(reason):
    client = Images()
    req = _request(True, False)
    if reason != "operation":
        client.operation = req.operation
    if reason == "disabled":
        client.models[0].is_available = False
    if reason == "tool":
        client.available_media_tools = []
    if reason == "denied":
        client.permitted = False
    if reason == "model":
        req = replace(req, model="other")
    if reason == "mime":
        req = replace(req, image=(req.image or "").replace("image/png", "image/jpeg"))
    if reason == "corrupt":
        req = replace(req, image="data:image/png;base64," + b64encode(client.raw[:-12]).decode())
    if reason == "invalid":
        req = replace(req, image="data:image/png;base64,private-invalid")
    with pytest.raises((ModelSourceForwardingError, ClientPayloadError)):
        await client.run(req)
    assert not client.calls and not client.chats and not client.reads and not client.settled


@pytest.mark.parametrize("fault", ["stall", "cancel"])
async def test_timeout_and_cancellation_release_streams(fault):
    client = Images()
    client.fault = fault
    clock = VirtualClock()
    scheduler = VirtualScheduler(clock)
    task = asyncio.create_task(client.run(_request(False, True), clock=clock, scheduler=scheduler))
    try:
        async with asyncio.timeout(3):
            await client.blocked.wait()
        if fault == "stall":
            await scheduler.advance(610)
            assert task.done()
            with pytest.raises(ModelSourceForwardingError) as error:
                await task
            assert error.value.status_code == 504
        else:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await scheduler.drain()
    assert not scheduler.owned_tasks and not scheduler.pending_timers
    assert client.closed == 1 and client.media_closed == int(fault == "cancel")
    assert not client.sent and not client.settled
