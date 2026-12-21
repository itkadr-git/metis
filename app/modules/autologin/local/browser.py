from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from time import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import aiohttp

from app.core.clients.antigravity import (
    ANTIGRAVITY_OAUTH_CALLBACK_PATH,
    ANTIGRAVITY_OAUTH_CALLBACK_PORT,
    callback_redirect_uri,
)
from app.core.clients.http import lease_http_session
from app.modules.autologin.local.screens import FrameSnapshot, InputSnapshot, PageSnapshot, SwitchSnapshot
from app.modules.autologin.local.supervisor import BrowserControlError, BrowserWindowNotFound

_SCREEN_W = 1280
_SCREEN_H = 800
_MIN_SHOT_W = 480
_MAX_JSON_BYTES = 16 * 1024
_MAX_PAGE_BYTES = 512 * 1024
_MAX_TYPED_LENGTH = 256
_FOCUS_KINDS = frozenset({"email", "password", "code", "phone", "first"})
_ALLOWED_KEYS = frozenset({"ctrl+a", "BackSpace", "Return", "alt+Left"})
type _Payload = dict[str, str | int | bool | list[str]]
_MAX_JPEG_BYTES = 2 * 1024 * 1024

# The one-time authorization code Google displays on the manual
# ``codeassist.google.com/authcode`` page. The login-browser agent's ``/find``
# endpoint returns the first match of a caller-supplied regular expression
# over the page address, the visible text and the non-password field values,
# so the seam below is deliberately narrow: the pattern is a repository
# constant (the same Google code family the Antigravity connector reads in
# production), and any returned value that does not full-match the strict
# shape is refused as a browser error instead of reaching a caller. The match
# is never logged anywhere.
GOOGLE_AUTH_CODE_PATTERN = r"4/[0-9A-Za-z_-]{20,}"
_AUTH_CODE_SHAPE = re.compile(r"4/[0-9A-Za-z_-]{20,512}")

# The loopback OAuth callback the Antigravity authorization redirects to after
# consent. No local server is bound: the login browser attempts to open the
# address and the connection is refused, while the attempted address (query
# included) stays visible to the agent's ``/find``. Like ``find_auth_code``,
# the seam below is deliberately narrow: the pattern is derived from the
# Antigravity client's own callback constants (never the Gemini pair), and a
# returned match is accepted only when it parses back into exactly that
# scheme/host/port/path with one strictly shaped code and state. The values
# are never logged anywhere.
_CALLBACK_QUERY_FIELD = (
    r"(?:code=4(?:/|%2[Ff])[0-9A-Za-z_-]{20,512}|state=[0-9a-f]{64}|(?:scope|authuser|prompt|hd|iss)=[^&\s#]+)"
)
ANTIGRAVITY_CALLBACK_PATTERN = (
    re.escape(callback_redirect_uri()) + r"\?" + _CALLBACK_QUERY_FIELD + r"(?:&" + _CALLBACK_QUERY_FIELD + r")*(?=\s|$)"
)
_CALLBACK_CODE_SHAPE = re.compile(r"4/[0-9A-Za-z_-]{20,512}")
_CALLBACK_STATE_SHAPE = re.compile(r"[0-9a-f]{64}")
_CALLBACK_MAX_LENGTH = 2048
_JPEG_FRAMES = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})

logger = logging.getLogger(__name__)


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
        allowed_hosts: Sequence[str] | None = None,
    ) -> None:
        base_url = base_url.rstrip("/")
        if not _http_host(base_url) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
            raise ValueError("Invalid browser agent configuration")
        if urlsplit(base_url).path or "?" in base_url or "#" in base_url:
            raise ValueError("Invalid browser agent configuration")
        hosts = tuple(allowed_hosts) if allowed_hosts is not None else ("openai.com", "chatgpt.com")
        if not hosts or any(not host or host != host.lower() or " " in host or "/" in host for host in hosts):
            raise ValueError("Invalid browser navigation allowlist")
        self._allowed_hosts = hosts
        self._base_url = base_url
        self._token = token
        self._session = session
        self._owns_session = session is None
        self._stopped = asyncio.Event() if stopped is None else stopped
        self._stop = stop
        self._closing = False
        self._close_lock = asyncio.Lock()

    async def snapshot(self) -> PageSnapshot:
        data = _json_object(await self._request("GET", "/page"))
        return _page_snapshot(data)

    async def goto(self, url: str) -> None:
        if not isinstance(url, str) or not _navigation_allowed(url, self._allowed_hosts):
            raise ValueError("Invalid browser navigation URL")
        await self._post("/goto", {"url": url})
        logger.info(
            "Autologin browser navigation accepted client=%s target_host=%s",
            urlsplit(self._base_url).hostname or "unknown",
            _http_host(url, https_only=True),
        )

    async def wait_ready(self) -> bool:
        raw = await self._request("GET", "/ready", query={"t": 15}, timeout=25)
        return _action_result(raw)

    async def click_texts(self, texts: Sequence[str]) -> bool:
        if (
            not isinstance(texts, Sequence)
            or isinstance(texts, (str, bytes))
            or not 1 <= len(texts) <= 10
            or any(not _valid_text(text, 160) for text in texts)
        ):
            raise ValueError("Invalid browser button text")
        return await self._post_result("/clickbtn", {"texts": list(texts)})

    async def focus(self, kind: str) -> bool:
        if not isinstance(kind, str) or kind not in _FOCUS_KINDS:
            raise ValueError("Invalid browser focus kind")
        return await self._post_result("/focus", {"kind": kind})

    async def type_text(self, text: str) -> None:
        if not _valid_text(text, _MAX_TYPED_LENGTH, allow_spaces=True):
            raise ValueError("Invalid browser input text")
        await self._post("/type", {"text": text, "human": True}, timeout=30 + len(text))

    async def submit(self) -> bool:
        return await self._post_result("/submit", {})

    async def key(self, key: str) -> None:
        if not isinstance(key, str) or key not in _ALLOWED_KEYS:
            raise ValueError("Invalid browser key")
        await self._post("/key", {"key": key})

    async def scroll(self, dy: int) -> None:
        if type(dy) is not int or not -1280 <= dy <= 1280:
            raise ValueError("Invalid browser scroll amount")
        await self._post("/scroll", {"dy": dy})

    async def click_switch(self, match: str) -> bool:
        if not _valid_text(match, 160):
            raise ValueError("Invalid browser switch match")
        return await self._post_result("/clickswitch", {"match": match})

    async def find_auth_code(self) -> str | None:
        """The one-time authorization code shown on the manual redirect page.

        The page-local ``/find`` exposure for Gemini: the pattern is fixed and
        the returned match is accepted only when it full-matches the strict
        authorization-code shape, so an over-broad page match can never reach
        a caller. ``None`` means the page does not show a code yet; any
        malformed answer raises the fixed browser error. The match is never
        logged.
        """

        data = _json_object(await self._request("POST", "/find", payload={"pattern": GOOGLE_AUTH_CODE_PATTERN}))
        found = data.get("found")
        if not isinstance(found, bool):
            raise BrowserControlError("Browser agent returned an invalid find result")
        if not found:
            return None
        match = data.get("match")
        if not isinstance(match, str) or _AUTH_CODE_SHAPE.fullmatch(match) is None:
            raise BrowserControlError("Browser agent returned an unexpected find result")
        return match

    async def find_oauth_callback(self) -> tuple[str, str] | None:
        """The loopback OAuth callback address of one Antigravity authorization.

        The loopback callback is read through the browser's navigation-history
        endpoint, so Chromium's error page cannot erase it; older agents fall
        back to the page-local ``/find``. The pattern is fixed to the
        Antigravity client's callback address, and the returned match is
        accepted only when it re-parses into exactly that scheme, host, port
        and path carrying one strictly shaped ``code`` and ``state`` -- so a
        foreign callback (another flow, provider, port or path) or a malformed
        value can never reach a caller. ``None`` means the page does not show
        the callback address yet; any other answer raises the fixed browser
        error. The code and state are never logged.
        """

        try:
            data = _json_object(
                await self._request("POST", "/find_history", payload={"pattern": ANTIGRAVITY_CALLBACK_PATTERN})
            )
        except _EndpointNotFound:
            data = _json_object(await self._request("POST", "/find", payload={"pattern": ANTIGRAVITY_CALLBACK_PATTERN}))
        found = data.get("found")
        if not isinstance(found, bool):
            raise BrowserControlError("Browser agent returned an invalid find result")
        if not found:
            return None
        match = data.get("match")
        if not isinstance(match, str):
            raise BrowserControlError("Browser agent returned an unexpected find result")
        return _parse_oauth_callback(match)

    async def phone_country(self, info: Mapping[str, str]) -> dict[str, bool] | None:
        iso, dial = info.get("iso"), info.get("dial")
        name, name_ru = info.get("name"), info.get("name_ru", "")
        if (
            not isinstance(iso, str)
            or not re.fullmatch(r"[A-Z]{2}", iso)
            or not isinstance(dial, str)
            or not re.fullmatch(r"[1-9][0-9]{0,3}", dial)
            or not isinstance(name, str)
            or not _valid_text(name, 128)
            or (name_ru != "" and not _valid_text(name_ru, 128))
        ):
            raise ValueError("Invalid browser phone country")
        try:
            ok = await self._post_result(
                "/phone_country", {"iso": iso, "dial": dial, "name": name, "name_ru": name_ru}, timeout=40
            )
        except _EndpointNotFound:
            return None
        return {"ok": ok}

    async def sms_channel(self) -> dict[str, bool]:
        result = _json_object(await self._request("POST", "/sms_channel", payload={}, timeout=20))
        found, checked = result.get("found"), result.get("checked")
        if not isinstance(found, bool) or not isinstance(checked, bool):
            raise BrowserControlError("Browser agent returned an invalid SMS channel result")
        return {"found": found, "checked": checked}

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

    async def captcha_click(self, x: int, y: int) -> bool:
        try:
            return await self._post_result("/captcha_click", {})
        except _EndpointNotFound:
            await self.click(x, y)
            return True

    async def reload(self) -> None:
        try:
            await self._post("/reload", {})
            return
        except _EndpointNotFound:
            pass
        status = await self._status()
        if status.state == "starting" or not _navigation_allowed(status.url, self._allowed_hosts):
            raise BrowserControlError("Browser agent cannot reload the current page")
        try:
            await self._post("/go", {"url": status.url})
        except _EndpointNotFound:
            # The checked-in legacy Chromium agent calls this endpoint /goto.
            await self._post("/goto", {"url": status.url})

    async def back(self) -> None:
        await self.key("alt+Left")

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

    async def _post(self, path: str, payload: _Payload, *, timeout: int = 15) -> None:
        if not await self._post_result(path, payload, timeout=timeout):
            raise BrowserControlError("Browser agent rejected the action")

    async def _post_result(self, path: str, payload: _Payload, *, timeout: int = 15) -> bool:
        return _action_result(await self._request("POST", path, payload=payload, timeout=timeout))

    async def _request(
        self,
        method: str,
        path: str,
        *,
        payload: _Payload | None = None,
        query: dict[str, int] | None = None,
        jpeg: bool = False,
        timeout: int = 15,
    ) -> bytes:
        self._ensure_open()
        limit = _MAX_JPEG_BYTES if jpeg else (_MAX_PAGE_BYTES if path == "/page" else _MAX_JSON_BYTES)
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
                    timeout=aiohttp.ClientTimeout(total=timeout),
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


def _action_result(body: bytes) -> bool:
    ok = _json_object(body).get("ok")
    if not isinstance(ok, bool):
        raise BrowserControlError("Browser agent returned an invalid action result")
    return ok


def _parse_oauth_callback(url: str) -> tuple[str, str]:
    """Re-parse one ``/find`` match into the strict ``(code, state)`` pair.

    Anything that is not exactly the pinned loopback callback address -- wrong
    scheme, host, port or path, extra credentials or fragment, a missing or
    duplicated parameter, or a value outside its strict shape -- is refused as
    a browser error instead of reaching a caller.
    """

    invalid = BrowserControlError("Browser agent returned an unexpected find result")
    if not url or len(url) > _CALLBACK_MAX_LENGTH or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise invalid
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise invalid from None
    if (
        parsed.scheme != "http"
        or (parsed.hostname or "").lower() != "localhost"
        or port != ANTIGRAVITY_OAUTH_CALLBACK_PORT
        or parsed.path != ANTIGRAVITY_OAUTH_CALLBACK_PATH
        or parsed.username is not None
        or parsed.fragment
    ):
        raise invalid
    pairs = parse_qs(parsed.query, keep_blank_values=True)
    if set(pairs) - {"code", "state", "scope", "authuser", "prompt", "hd", "iss"} or any(
        len(values) != 1 for values in pairs.values()
    ):
        raise invalid
    codes = pairs.get("code", [])
    states = pairs.get("state", [])
    if len(codes) != 1 or len(states) != 1:
        raise invalid
    code, state = codes[0], states[0]
    if _CALLBACK_CODE_SHAPE.fullmatch(code) is None or _CALLBACK_STATE_SHAPE.fullmatch(state) is None:
        raise invalid
    return code, state


def _valid_text(value: object, limit: int, *, allow_spaces: bool = False) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and (allow_spaces or bool(value.strip()))
        and value.isprintable()
    )


def _invalid_snapshot() -> BrowserControlError:
    return BrowserControlError("Browser agent returned an invalid page snapshot")


def _snapshot_object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid_snapshot()
    return value


def _snapshot_text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        raise _invalid_snapshot()
    return value[:limit]


def _snapshot_bool(value: object) -> bool:
    if not isinstance(value, bool):
        raise _invalid_snapshot()
    return value


def _snapshot_items(data: dict[str, Any], key: str, limit: int) -> list[Any]:
    items = data.get(key, [])
    if not isinstance(items, list):
        raise _invalid_snapshot()
    return items[:limit]


def _input_snapshot(value: object) -> InputSnapshot:
    item = _snapshot_object(value)
    return InputSnapshot(
        type=_snapshot_text(item.get("type", "text"), 64),
        name=_snapshot_text(item.get("name", ""), 256),
        id=_snapshot_text(item.get("id", ""), 256),
        ac=_snapshot_text(item.get("ac", ""), 256),
        im=_snapshot_text(item.get("im", ""), 64),
        ph=_snapshot_text(item.get("ph", ""), 256),
        aria=_snapshot_text(item.get("aria", ""), 256),
        disabled=_snapshot_bool(item.get("disabled", False)),
        filled=_snapshot_bool(item.get("filled", False)),
    )


def _switch_snapshot(value: object) -> SwitchSnapshot:
    item = _snapshot_object(value)
    return SwitchSnapshot(
        label=_snapshot_text(item.get("label"), 160),
        checked=_snapshot_bool(item.get("checked", False)),
        disabled=_snapshot_bool(item.get("disabled", False)),
    )


def _page_snapshot(data: dict[str, Any]) -> PageSnapshot:
    ready = data.get("ready")
    if ready is not None and ready not in ("loading", "interactive", "complete"):
        raise _invalid_snapshot()
    combos = data.get("combos", 0)
    if type(combos) is not int or combos < 0:
        raise _invalid_snapshot()
    return PageSnapshot(
        url=_snapshot_text(data.get("url", ""), 4096),
        title=_snapshot_text(data.get("title", ""), 512),
        text=_snapshot_text(data.get("text", ""), 4000),
        inputs=tuple(_input_snapshot(value) for value in _snapshot_items(data, "inputs", 128)),
        switches=tuple(_switch_snapshot(value) for value in _snapshot_items(data, "switches", 128)),
        frames=tuple(FrameSnapshot(_snapshot_text(value, 4096)) for value in _snapshot_items(data, "frames", 10)),
        buttons=tuple(_snapshot_text(value, 80) for value in _snapshot_items(data, "buttons", 40)),
        has_prompt=_snapshot_bool(data.get("hasPrompt", False)),
        combos=min(combos, 128),
        busy=_snapshot_bool(data.get("busy", False)),
        ready=ready,
    )


def _navigation_allowed(url: str, allowed_hosts: Sequence[str]) -> bool:
    """Whether the https URL targets one of the attempt's allowlisted domains.

    The default allowlist stays the OpenAI sign-in pair; a GitHub Copilot or Grok
    attempt passes its own hosts (GitHub or xAI sign-in hosts) so the device-flow page can
    be opened.
    """

    host = _http_host(url, https_only=True)
    return any(host == domain or host.endswith(f".{domain}") for domain in allowed_hosts)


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
