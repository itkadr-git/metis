from __future__ import annotations

import asyncio
from base64 import b64decode
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.core.openai.images import V1ImageResponse
from app.core.utils.sse import parse_sse_data_json
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.proxy import gemini_web_images as web
from tests.integration.test_gemini_web_images import _SCOPE, _URL, Images, _request, _sample
from tests.simulation.virtual_time import VirtualClock, VirtualScheduler

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_NEXT = _URL + "?a=%2B&b=private-signature"


class Headers(dict[str, list[str]]):
    def get_list(self, name: str) -> list[str]:
        return self.get(name.lower(), [])


class Response:
    def __init__(self, data: bytes, content_type: str = "image/png") -> None:
        self.data = data
        self.headers = Headers({"content-type": [content_type], "content-length": [str(len(data))]})
        self.url = ""
        self.status_code = 200
        self.redirect_count = 0
        self.fault = ""
        self.started = asyncio.Event()
        self.finished = False

    async def aiter_content(self) -> AsyncGenerator[bytes, None]:
        try:
            yield self.data[:5]
            self.started.set()
            if self.fault == "stall":
                await asyncio.Event().wait()
            yield self.data[5:]
            if self.fault == "late":
                raise OSError("private-transport")
            if self.fault == "timeout":

                class TransferTimeout(OSError):
                    code = 28

                raise TransferTimeout("private-timeout")
        finally:
            self.finished = True


class Session:
    def __init__(self, owner: Images, *responses: Response) -> None:
        self.owner = owner
        owner.client = self
        self.responses = responses
        self.requests: list[str] = []
        self.closed = 0
        self.retry = SimpleNamespace(count=0)
        self.debug = False
        self.auth = self.params = self.base_url = None
        self.curl_options = {}
        self.headers = {"Authorization": "private-header", "X-Private": "private-header"}
        self.cookies = SimpleNamespace(jar=[SimpleNamespace(domain=".google.com")])
        self.after_read = ""

    @asynccontextmanager
    async def stream(self, method, url, **kwargs):
        assert self.owner.closed == len(self.owner.chats) > 0 and self.closed == len(self.requests)
        assert method == "GET" and kwargs["allow_redirects"] is False and kwargs["max_redirects"] == 0
        assert kwargs["verify"] is kwargs["proxy_verify"] is kwargs["discard_cookies"] is True
        assert kwargs["accept_encoding"] is None and kwargs["headers"]["Accept-Encoding"] == "identity"
        assert kwargs["quote"] is False and 1 <= kwargs["stream_buffer_chunks"] <= 2
        assert all(kwargs["headers"][name] is None for name in self.headers)
        assert kwargs["default_headers"] is False and all(t > 0 for t in kwargs["timeout"])
        index = len(self.requests)
        self.requests.append(url)
        response = self.responses[index]
        response.url = response.url or url
        try:
            yield response
        finally:
            self.closed += 1
            if self.after_read == "revoke":
                self.owner.permitted = False
            if self.after_read == "rotate":
                self.owner.client = object()
            if self.after_read == "retry":
                self.retry.count = 1
            if self.after_read == "close_error":
                raise RuntimeError("private-close")


async def _deliver(owner: Images, stream: bool = True, **kwargs):
    async def send(frame: str) -> None:
        assert owner.settled == [owner.operation]
        owner.sent.append(frame)

    return await web.deliver_gemini_web_image(
        _SCOPE,
        owner,
        _request(owner.operation == "edit", stream),
        authorize=owner.access,
        confirm_unmetered=owner.confirm,
        send=send if stream else None,
        **kwargs,
    )


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("hops", [0, 1, 5])
async def test_default_media_exchange(stream, hops, caplog):
    owner = Images()
    owner.operation = "edit" if stream else "generation"
    locations = [_NEXT + str(i) for i in range(hops)]
    pointers = [Response((url + "\n").encode(), "text/plain; charset=UTF-8") for url in locations]
    result = Response(_sample("WEBP", "blue"), "application/octet-stream")
    del result.headers["content-length"]
    result.headers["transfer-encoding"] = ["chunked"]
    session = Session(owner, *pointers, result)
    response = await _deliver(owner, stream)
    assert session.requests == [_URL, *locations] and session.closed == hops + 1
    assert all(r.finished for r in session.responses) and owner.settled == [owner.operation]
    if stream:
        event, end = owner.sent
        body = parse_sse_data_json(event)
        assert response is None and body and body["type"] == "image_edit.completed" and end == "data: [DONE]\n\n"
        assert body["output_format"] == "webp" and "private-" not in event
        encoded = body["b64_json"]
    else:
        assert isinstance(response, V1ImageResponse) and response.output_format == "webp"
        encoded = response.data[0].b64_json
    assert isinstance(encoded, str) and b64decode(encoded, validate=True) == result.data
    assert "private-" not in caplog.text and encoded not in caplog.text


@pytest.mark.parametrize(
    "reason", ["missing", "retry", "auth", "params", "base_url", "debug", "curl_options", "host", "cookie", "unscoped"]
)
async def test_reject_incompatible_session_before_generation(reason):
    owner = Images()
    session = Session(owner)
    if reason == "missing":
        owner.client = object()
    elif reason == "retry":
        session.retry.count = 1
    elif reason in ("host", "cookie"):
        session.headers[reason.upper()] = "private-value"
    elif reason == "unscoped":
        session.cookies.jar[0].domain = ""
    else:
        setattr(session, reason, True)
    with pytest.raises(ModelSourceForwardingError):
        await _deliver(owner)
    assert not owner.calls and not session.requests and not owner.settled and not owner.sent


@pytest.mark.parametrize("reason", ["foreign", "other_session", "changed", "revoke", "rotated", "host"])
async def test_reject_unconfirmed_location_before_read(reason):
    owner = Images()
    owner.fault = reason
    session = Session(owner)
    with pytest.raises(ModelSourceForwardingError):
        await _deliver(owner)
    assert owner.closed == 1 and not session.requests and not owner.settled and not owner.sent


@pytest.mark.parametrize(
    "pointer",
    [
        _URL,
        _NEXT + "#",
        _NEXT + "#other",
        _NEXT + "\\",
        _NEXT + "\nprivate-line",
        _NEXT + " " * 8200,
        "https://lh3.googleusercontent.com/",
        "https://lh3.googleusercontent.com.invalid/private",
        "https://lh3.googleusercontent.com@invalid/private",
        "https://user@lh3.googleusercontent.com/private",
        "https://lh3.googleusercontent.com:443/private",
        "http://lh3.googleusercontent.com/private",
        "//invalid/private",
        "/private",
        "é",
    ],
)
async def test_reject_invalid_pointer(pointer, caplog):
    owner = Images()
    response = Response(pointer.encode(), "text/plain")
    del response.headers["content-length"]
    session = Session(owner, response)
    with pytest.raises(ModelSourceForwardingError) as error:
        await _deliver(owner)
    assert session.requests == [_URL] and session.closed == 1 and response.finished
    assert not owner.settled and not owner.sent and "private-" not in str(error.value) + caplog.text


@pytest.mark.parametrize("cycle", [False, True])
async def test_pointer_budget_and_cycle(cycle):
    owner = Images()
    targets = [_NEXT, _URL] if cycle else [_NEXT + str(i) for i in range(6)]
    session = Session(owner, *(Response(url.encode(), "text/plain") for url in targets))
    with pytest.raises(ModelSourceForwardingError):
        await _deliver(owner)
    assert session.requests == [_URL, *targets[:-1]] and session.closed == len(targets)
    assert not owner.settled and not owner.sent


@pytest.mark.parametrize(
    ("fault", "pointer"),
    [(reason, pointer) for reason in ("revoke", "rotate", "close_error") for pointer in (True, False)]
    + [("retry", True)],
)
async def test_access_and_session_rechecked_after_close(fault, pointer):
    owner = Images()
    session = Session(owner, Response(_NEXT.encode(), "text/plain") if pointer else Response(owner.raw))
    session.after_read = fault
    with pytest.raises(ModelSourceForwardingError) as error:
        await _deliver(owner)
    assert error.value.status_code == (403 if fault in ("revoke", "rotate") else 502)
    assert session.requests == [_URL] and session.closed == 1 and not owner.sent and not owner.settled


@pytest.mark.parametrize(
    "fault",
    [
        "status",
        "partial",
        "redirect",
        "effective_url",
        "encoding",
        "range",
        "duplicate",
        "both",
        "bad_transfer",
        "negative",
        "long",
        "short",
        "declared",
        "actual",
        "type",
        "duplicate_type",
        "no_type",
        "late",
        "timeout",
    ],
)
async def test_failed_transfer_is_private_and_never_replayed(fault, monkeypatch, caplog):
    owner = Images()
    response = Response(owner.raw)
    session = Session(owner, response)
    response.fault = fault
    response.status_code = {"status": 302, "partial": 206}.get(fault, 200)
    response.redirect_count = int(fault == "redirect")
    if fault == "effective_url":
        response.url = _NEXT
    size = str(len(owner.raw))
    overrides = {
        "encoding": ("content-encoding", ["gzip"]),
        "range": ("content-range", ["bytes 0-5/6"]),
        "duplicate": ("content-length", [size, size]),
        "both": ("transfer-encoding", ["chunked"]),
        "bad_transfer": ("transfer-encoding", ["gzip, chunked"]),
        "negative": ("content-length", ["-1"]),
        "long": ("content-length", [str(len(owner.raw) - 1)]),
        "short": ("content-length", [str(len(owner.raw) + 1)]),
        "type": ("content-type", ["text/html"]),
        "duplicate_type": ("content-type", ["image/png", "text/plain"]),
    }
    if fault in overrides:
        key, values = overrides[fault]
        response.headers[key] = values
    if fault == "no_type":
        del response.headers["content-type"]
    if fault in ("actual", "bad_transfer"):
        del response.headers["content-length"]
    if fault in ("declared", "actual"):
        monkeypatch.setattr(web, "_MAX_MEDIA_BYTES", 8)
    with pytest.raises(ModelSourceForwardingError) as error:
        await _deliver(owner)
    assert error.value.status_code == (504 if fault == "timeout" else 502)
    assert session.requests == [_URL] and session.closed == len(owner.calls) == 1
    assert response.finished == (fault in ("actual", "long", "short", "late", "timeout"))
    assert not owner.sent and not owner.settled and "private-" not in str(error.value) + caplog.text


@pytest.mark.parametrize("cancel", [False, True])
async def test_interruption_after_first_bytes_releases_response(cancel):
    owner = Images()
    response = Response(owner.raw)
    response.fault = "stall"
    session = Session(owner, response)
    clock = VirtualClock()
    scheduler = VirtualScheduler(clock)
    task = asyncio.create_task(_deliver(owner, clock=clock, scheduler=scheduler))
    try:
        async with asyncio.timeout(3):
            await response.started.wait()
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await scheduler.advance(610)
            with pytest.raises(ModelSourceForwardingError) as error:
                await task
            assert error.value.status_code == 504
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await scheduler.drain()
    assert session.requests == [_URL] and response.finished and session.closed == 1
    assert not scheduler.owned_tasks and not scheduler.pending_timers and not owner.sent and not owner.settled
