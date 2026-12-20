from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, cast

import aiohttp
import pytest

from app.modules.autologin.local import browser
from app.modules.autologin.local.browser import BrowserAgentClient
from app.modules.autologin.local.supervisor import BrowserControlError, BrowserHandle, BrowserWindowNotFound

_ORIGIN = "http://browser.invalid:7900"
_TOKEN = "fixture-attempt-token"


class _Stream:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.offset = 0

    async def read(self, size: int) -> bytes:
        end = min(self.offset + size, len(self.data))
        chunk = self.data[self.offset : end]
        self.offset = end
        return chunk


@dataclass
class _Response:
    status: int
    content: _Stream
    content_type: str = "application/json"
    content_length: int | None = None


class _Session:
    def __init__(self, *responses: _Response | Exception) -> None:
        self.responses = iter(responses)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.released = 0
        self.closed = False

    @asynccontextmanager
    async def request(self, method: str, url: str, **kwargs: Any) -> AsyncGenerator[_Response]:
        self.calls.append((method, url.removeprefix(_ORIGIN), kwargs))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        try:
            yield response
        finally:
            self.released += 1

    async def close(self) -> None:
        self.closed = True


def _json(payload: object, status: int = 200) -> _Response:
    return _Response(status, _Stream(json.dumps(payload).encode()))


def _jpeg(width: int, height: int) -> bytes:
    # Synthetic JPEG frame metadata, sufficient for the client's dimension check.
    return b"\xff\xd8\xff\xc0\x00\x0b\x08" + height.to_bytes(2) + width.to_bytes(2) + b"\x01\x01\x11\x00\xff\xd9"


def _client(session: _Session, **kwargs: Any) -> BrowserAgentClient:
    return BrowserAgentClient(_ORIGIN, _TOKEN, session=cast(aiohttp.ClientSession, session), **kwargs)


@pytest.mark.asyncio
async def test_screen_and_controls_preserve_protocol(monkeypatch: pytest.MonkeyPatch) -> None:
    jpeg = _jpeg(481, 301)
    session = _Session(
        _json(
            {
                "state": "ready",
                "step": "waiting_owner",
                "url": "https://auth.openai.com/path?private=yes",
                "title": "private page text",
            }
        ),
        _Response(200, _Stream(jpeg), "image/jpeg"),
        *(_json({"ok": True}) for _ in range(3)),
    )
    client: BrowserHandle = _client(session)
    monkeypatch.setattr(browser, "time", lambda: 200.0)

    assert await client.screen(481) == {
        "jpeg_b64": base64.b64encode(jpeg).decode("ascii"),
        "w": 481,
        "screen_w": 1280,
        "screen_h": 800,
        "state": "ready",
        "step": "waiting_owner",
        "url_host": "auth.openai.com",
        "ts": 200.0,
    }
    await client.click(1279, 799)
    await client.reload()
    await client.back()
    assert [(method, path) for method, path, _ in session.calls] == [
        ("GET", "/status"),
        ("GET", "/shot"),
        ("POST", "/click"),
        ("POST", "/reload"),
        ("POST", "/key"),
    ]
    assert session.calls[1][2]["params"] == {"w": 481, "q": 55}
    assert [call[2]["json"] for call in session.calls[2:]] == [{"x": 1279, "y": 799}, {}, {"key": "alt+Left"}]
    for _, _, kwargs in session.calls:
        assert kwargs["headers"]["Authorization"] == f"Bearer {_TOKEN}"
        assert kwargs["timeout"].total == 15
        assert kwargs["allow_redirects"] is False
        assert kwargs["auto_decompress"] is False
    assert _TOKEN not in repr(client)
    assert session.released == 5


@pytest.mark.asyncio
async def test_bad_dimensions_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, "time", lambda: 200.0)
    session = _Session(_json({}), _Response(200, _Stream(_jpeg(960, 599)), "image/jpeg"))
    client = _client(session)
    for width in (479, 1281, True):
        with pytest.raises(ValueError, match="Invalid screenshot width"):
            await client.screen(width)
    for x, y in ((-1, 0), (0, -1), (1280, 0), (0, 800), (True, 0)):
        with pytest.raises(ValueError, match="outside the browser viewport"):
            await client.click(x, y)
    assert session.calls == []
    with pytest.raises(BrowserControlError, match="invalid screenshot"):
        await client.screen(960)


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_goto", [False, True])
async def test_reload_falls_back_on_404(legacy_goto: bool) -> None:
    url = "https://auth.openai.com/codex/device?keep=value"
    responses = [_json({}, 404), _json({"state": "ready", "url": url})]
    if legacy_goto:
        responses.append(_json({}, 404))
    responses.append(_json({"ok": True}))
    session = _Session(*responses)
    await _client(session).reload()
    assert [call[1] for call in session.calls] == ["/reload", "/status", "/go"] + (["/goto"] if legacy_goto else [])
    assert all(call[2]["json"] == {"url": url} for call in session.calls[2:])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "",
        "about:blank",
        "http://auth.openai.com",
        "https://openai.com.example.invalid",
        "https://private@openai.com",
        "https://openai.com:8443",
        "https://openai.com\\@example.invalid",
    ],
)
async def test_reload_does_not_navigate_unsuitable_urls(url: str) -> None:
    session = _Session(_json({}, 404), _json({"state": "ready", "url": url}))
    with pytest.raises(BrowserControlError, match="cannot reload the current page"):
        await _client(session).reload()
    assert [call[1] for call in session.calls] == ["/reload", "/status"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [302, 401, 503])
async def test_reload_rejection_does_not_read_error_body_or_fall_back(status: int) -> None:
    response = _json({"error": _TOKEN}, status)
    session = _Session(response)
    with pytest.raises(BrowserControlError, match="^Browser agent rejected the request$"):
        await _client(session).reload()
    assert [call[1] for call in session.calls] == ["/reload"]
    assert response.content.offset == 0
    assert session.released == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("shot", [False, True])
@pytest.mark.parametrize("known_length", [False, True])
async def test_bounded_success_response_reads(shot: bool, known_length: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser, "_MAX_JPEG_BYTES" if shot else "_MAX_JSON_BYTES", 10)
    response = _Response(
        200, _Stream(b"x" * 50), "image/jpeg" if shot else "application/json", 50 if known_length else None
    )
    session = _Session(*([_json({})] if shot else []), response)
    with pytest.raises(BrowserControlError, match="response is too large"):
        await _client(session).screen(960)
    assert response.content.offset == (0 if known_length else 11)
    assert session.released == (2 if shot else 1)


@pytest.mark.asyncio
async def test_invalid_payloads_and_transport_errors_are_sanitized() -> None:
    session = _Session(
        _Response(200, _Stream(_TOKEN.encode())),
        _json({"ok": False, "error": _TOKEN}),
        aiohttp.ClientConnectionError(_TOKEN),
    )
    client = _client(session)
    for message in ("returned invalid JSON", "rejected the action", "request failed"):
        with pytest.raises(BrowserControlError, match=f"^Browser agent {message}$") as caught:
            await client.back()
        assert caught.value.__cause__ is None
        assert caught.value.__context__ is None


@pytest.mark.asyncio
async def test_close_releases_owned_resources_and_unblocks_waiters(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session(_json({"ok": True}))
    monkeypatch.setattr(browser.aiohttp, "ClientSession", lambda **kwargs: session)
    stops = 0

    async def stop() -> None:
        nonlocal stops
        stops += 1

    client = BrowserAgentClient(_ORIGIN, _TOKEN, stop=stop)
    await client.back()
    waiter = asyncio.create_task(client.wait())
    await asyncio.sleep(0)
    assert not waiter.done()
    await asyncio.gather(client.close(), client.close())
    await asyncio.wait_for(waiter, timeout=1)
    assert session.closed
    assert stops == 1
    with pytest.raises(BrowserWindowNotFound):
        await client.back()
    assert len(session.calls) == 1


@pytest.mark.asyncio
async def test_wait_observes_launcher_exit_and_close_keeps_borrowed_session() -> None:
    session = _Session()
    stopped = asyncio.Event()
    client = _client(session, stopped=stopped)
    stopped.set()
    await asyncio.wait_for(client.wait(), timeout=1)
    await client.close()
    assert not session.closed
    with pytest.raises(BrowserWindowNotFound):
        await client.reload()


@pytest.mark.asyncio
async def test_stop_error_is_sanitized_and_unblocks_wait() -> None:
    async def stop() -> None:
        raise OSError(_TOKEN)

    client = _client(_Session(), stop=stop)
    with pytest.raises(BrowserControlError, match="^Browser agent close failed$") as caught:
        await client.close()
    assert caught.value.__context__ is None
    await asyncio.wait_for(client.wait(), timeout=1)
    await client.close()
