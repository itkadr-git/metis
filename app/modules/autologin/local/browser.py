from __future__ import annotations

import asyncio
import base64
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import time
from typing import Any
from urllib.parse import urlsplit

import aiohttp

from app.core.clients.http import lease_http_session
from app.modules.autologin.local.supervisor import BrowserControlError, BrowserWindowNotFound

_SCREEN_W = 1280
_SCREEN_H = 800
_MIN_SHOT_W = 480
_MAX_JSON_BYTES = 16 * 1024
_MAX_JPEG_BYTES = 2 * 1024 * 1024
_JPEG_FRAMES = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})


class _EndpointNotFound(BrowserControlError):
    pass


@dataclass(frozen=True, slots=True)
class _Status:
    state: str | None
    step: str | None
    url: str


class BrowserAgentClient:
    """One attempt's HTTP handle. The launcher can supply its exit event and stop callback."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        session: aiohttp.ClientSession | None = None,
        stopped: asyncio.Event | None = None,
        stop: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        base_url = base_url.rstrip("/")
        if not _http_host(base_url) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
            raise ValueError("Invalid browser agent configuration")
        if urlsplit(base_url).path or "?" in base_url or "#" in base_url:
            raise ValueError("Invalid browser agent configuration")
        self._base_url = base_url
        self._token = token
        self._session = session
        self._owns_session = session is None
        self._stopped = asyncio.Event() if stopped is None else stopped
        self._stop = stop
        self._closing = False
        self._close_lock = asyncio.Lock()

    async def screen(self, width: int) -> dict[str, Any]:
        if type(width) is not int or not _MIN_SHOT_W <= width <= _SCREEN_W:
            raise ValueError("Invalid screenshot width")
        status = await self._status()
        jpeg = await self._request("GET", "/shot", query={"w": width, "q": 55}, jpeg=True)
        height = (width * _SCREEN_H + _SCREEN_W // 2) // _SCREEN_W
        if _jpeg_size(jpeg) != (width, height):
            raise BrowserControlError("Browser agent returned an invalid screenshot")
        return {
            "jpeg_b64": base64.b64encode(jpeg).decode("ascii"),
            "w": width,
            "screen_w": _SCREEN_W,
            "screen_h": _SCREEN_H,
            "state": status.state,
            "step": status.step,
            "url_host": _http_host(status.url),
            "ts": time(),
        }

    async def click(self, x: int, y: int) -> None:
        if type(x) is not int or type(y) is not int or not (0 <= x < _SCREEN_W and 0 <= y < _SCREEN_H):
            raise ValueError("Click coordinates are outside the browser viewport")
        await self._post("/click", {"x": x, "y": y})

    async def reload(self) -> None:
        try:
            await self._post("/reload", {})
            return
        except _EndpointNotFound:
            pass
        status = await self._status()
        host = _http_host(status.url, https_only=True)
        if status.state == "starting" or not any(
            host == domain or host.endswith(f".{domain}") for domain in ("openai.com", "chatgpt.com")
        ):
            raise BrowserControlError("Browser agent cannot reload the current page")
        try:
            await self._post("/go", {"url": status.url})
        except _EndpointNotFound:
            # The checked-in legacy Chromium agent calls this endpoint /goto.
            await self._post("/goto", {"url": status.url})

    async def back(self) -> None:
        await self._post("/key", {"key": "alt+Left"})

    async def wait(self) -> None:
        await self._stopped.wait()

    async def close(self) -> None:
        async with self._close_lock:
            if self._closing:
                return
            self._closing = True
            self._token = ""
            try:
                try:
                    if self._owns_session and self._session is not None:
                        await self._session.close()
                finally:
                    if self._stop is not None and not self._stopped.is_set():
                        await self._stop()
                return
            except Exception:
                pass
            finally:
                self._stopped.set()
            raise BrowserControlError("Browser agent close failed")

    def _ensure_open(self) -> None:
        if self._closing or self._stopped.is_set():
            raise BrowserWindowNotFound("Browser window not available")

    async def _status(self) -> _Status:
        data = _json_object(await self._request("GET", "/status"))
        url = data.get("url")
        if url is not None and not isinstance(url, str):
            raise BrowserControlError("Browser agent returned invalid metadata")
        return _Status(_metadata_label(data.get("state")), _metadata_label(data.get("step")), url or "")

    async def _post(self, path: str, payload: dict[str, str | int]) -> None:
        data = _json_object(await self._request("POST", path, payload=payload))
        if data.get("ok") is not True:
            raise BrowserControlError("Browser agent rejected the action")

    async def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, str | int] | None = None,
        query: dict[str, int] | None = None,
        jpeg: bool = False,
    ) -> bytes:
        self._ensure_open()
        limit = _MAX_JPEG_BYTES if jpeg else _MAX_JSON_BYTES
        content_type = "image/jpeg" if jpeg else "application/json"
        try:
            if self._session is None:
                # The shared upstream connector may route through an external SOCKS proxy.
                self._session = aiohttp.ClientSession(trust_env=False, cookie_jar=aiohttp.DummyCookieJar())
            async with lease_http_session(self._session) as session:
                self._ensure_open()
                async with session.request(
                    method,
                    f"{self._base_url}{path}",
                    json=payload,
                    params=query,
                    headers={
                        "Authorization": f"Bearer {self._token}",
                        "Accept": content_type,
                        "Accept-Encoding": "identity",
                    },
                    timeout=aiohttp.ClientTimeout(total=15),
                    allow_redirects=False,
                    auto_decompress=False,
                    raise_for_status=False,
                ) as response:
                    if response.status == 404:
                        raise _EndpointNotFound("Browser agent endpoint is unavailable")
                    if not 200 <= response.status < 300:
                        raise BrowserControlError("Browser agent rejected the request")
                    if response.content_type != content_type:
                        raise BrowserControlError("Browser agent returned an invalid content type")
                    if response.content_length is not None and response.content_length > limit:
                        raise BrowserControlError("Browser agent response is too large")
                    body = bytearray()
                    while chunk := await response.content.read(min(64 * 1024, limit + 1 - len(body))):
                        body.extend(chunk)
                        if len(body) > limit:
                            raise BrowserControlError("Browser agent response is too large")
            self._ensure_open()
            return bytes(body)
        except (aiohttp.ClientError, OSError, ValueError, RuntimeError):
            pass
        raise BrowserControlError("Browser agent request failed")


def _json_object(body: bytes) -> dict[str, Any]:
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        pass
    else:
        if isinstance(data, dict):
            return data
    raise BrowserControlError("Browser agent returned invalid JSON")


def _metadata_label(value: object) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", value) else None


def _http_host(url: str, *, https_only: bool = False) -> str:
    if len(url) > 4096 or any(ord(char) <= 32 or ord(char) == 127 or char == "\\" for char in url):
        return ""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if parsed.scheme not in ({"https"} if https_only else {"https", "http"}) or parsed.username is not None:
            return ""
        port = parsed.port
        if https_only and port not in (None, 443):
            return ""
        return host
    except ValueError:
        return ""


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        return None
    offset = 2
    while offset + 4 <= len(data) - 2 and data[offset] == 0xFF:
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        if offset + 3 > len(data) - 2:
            break
        marker = data[offset]
        if marker in (0x00, 0xD8, 0xD9, 0xDA):
            break
        size = int.from_bytes(data[offset + 1 : offset + 3])
        end = offset + 1 + size
        if size < 2 or end > len(data) - 2:
            break
        if marker in _JPEG_FRAMES and size >= 11:
            height = int.from_bytes(data[offset + 4 : offset + 6])
            width = int.from_bytes(data[offset + 6 : offset + 8])
            return width, height
        offset = end
    return None
