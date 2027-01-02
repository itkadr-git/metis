"""Bounded HTTPS reads through the transport that owns a Gemini Web image."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from contextlib import AbstractAsyncContextManager, aclosing
from typing import Protocol, runtime_checkable
from urllib.parse import urlsplit

from app.modules.model_sources.forwarding import SOURCE_CONNECT_DEADLINE_SECONDS, source_stream_idle_seconds
from app.modules.model_sources.gemini_tools import GEMINI_MAX_PARTS

_MAX_LOCATION = 8192
_MAX_POINTERS = 5
_BINARY = ("image/png", "image/jpeg", "image/webp", "application/octet-stream")


class _Headers(Protocol):
    def get_list(self, name: str) -> list[str | None]: ...


class _Response(Protocol):
    url: str
    status_code: int
    redirect_count: int
    headers: _Headers

    def aiter_content(self) -> AsyncGenerator[bytes, None]: ...


class _Retry(Protocol):
    count: int


class _Cookie(Protocol):
    domain: str


class _Cookies(Protocol):
    jar: Iterable[_Cookie]


@runtime_checkable
class _Session(Protocol):
    retry: _Retry
    headers: Iterable[str]
    cookies: _Cookies
    auth: object
    base_url: object
    params: object
    curl_options: object
    debug: bool

    def stream(self, method: str, url: str, **kwargs: object) -> AbstractAsyncContextManager[_Response]: ...


def require_media_session(transport: object) -> _Session:
    if (
        not isinstance(transport, _Session)
        or not callable(transport.stream)
        or transport.retry.count != 0
        or transport.auth
        or transport.base_url
        or transport.params
        or transport.curl_options
        or transport.debug
        or any(name.lower() in ("host", "cookie") for name in transport.headers)
        or any(not cookie.domain for cookie in transport.cookies.jar)
    ):
        raise ValueError("Incompatible Gemini Web media session")
    return transport


def validate_gemini_media_url(url: str) -> str:
    if (
        type(url) is not str
        or len(url) > _MAX_LOCATION
        or not url.isascii()
        or not url.isprintable()
        or not url.startswith("https://lh3.googleusercontent.com/")
        or "\\" in url
        or " " in url
        or "#" in url
        or len(urlsplit(url).path) < 2
    ):
        raise ValueError("Invalid image location")
    return url


def _header(headers: _Headers, name: str) -> str | None:
    values = headers.get_list(name)
    if not values:
        return None
    if len(values) != 1 or not values[0] or not values[0].strip():
        raise ValueError("Invalid media header")
    return values[0].strip().lower()


def _framing(response: _Response, url: str, limit: int) -> tuple[bool, int | None]:
    if response.status_code != 200 or response.redirect_count != 0 or response.url != url:
        raise ValueError("Unexpected media response")
    headers = response.headers
    mime = (_header(headers, "content-type") or "").partition(";")[0].strip()
    pointer = mime == "text/plain"
    length = _header(headers, "content-length")
    transfer = _header(headers, "transfer-encoding")
    if (
        (not pointer and mime not in _BINARY)
        or headers.get_list("content-range")
        or _header(headers, "content-encoding") not in (None, "identity")
        or transfer not in (None, "chunked")
        or (transfer and length)
    ):
        raise ValueError("Invalid media framing")
    if length is None:
        return pointer, None
    if not length.isascii() or not length.isdecimal() or len(length) > 16:
        raise ValueError("Invalid media length")
    size = int(length)
    if not 0 < size <= (_MAX_LOCATION if pointer else limit):
        raise ValueError("Unexpected media size")
    return pointer, size


async def read_gemini_web_media(
    transport: object, url: str, check: Callable[[], Awaitable[None]], limit: int
) -> AsyncGenerator[bytes, None]:
    seen: set[str] = set()
    for _ in range(_MAX_POINTERS + 1):
        validate_gemini_media_url(url)
        if url in seen:
            raise ValueError("Repeated media location")
        seen.add(url)
        await check()
        session = require_media_session(transport)
        headers: dict[str, str | None] = {
            name: None for name in session.headers if name.lower() not in ("accept", "accept-encoding")
        }
        headers.update({"Accept": ", ".join((*_BINARY, "text/plain")), "Accept-Encoding": "identity"})
        location = bytearray()
        try:
            async with session.stream(
                "GET",
                url,
                headers=headers,
                default_headers=False,
                allow_redirects=False,
                max_redirects=0,
                quote=False,
                verify=True,
                proxy_verify=True,
                discard_cookies=True,
                accept_encoding=None,
                stream_buffer_chunks=2,
                timeout=(SOURCE_CONNECT_DEADLINE_SECONDS, source_stream_idle_seconds()),
            ) as response:
                pointer, declared = _framing(response, url, limit)
                maximum = declared if declared is not None else (_MAX_LOCATION if pointer else limit)
                received = parts = 0
                async with aclosing(response.aiter_content()) as chunks:
                    async for chunk in chunks:
                        parts += 1
                        if type(chunk) is not bytes or parts > GEMINI_MAX_PARTS or len(chunk) > maximum - received:
                            raise ValueError("Media limit exceeded")
                        received += len(chunk)
                        if pointer:
                            location.extend(chunk)
                        else:
                            yield chunk
                if not received or (declared is not None and received != declared):
                    raise ValueError("Incomplete media transfer")
        except OSError as exc:
            if getattr(exc, "code", None) == 28:  # CURLE_OPERATION_TIMEDOUT
                raise TimeoutError from None
            raise
        if not pointer:
            return
        url = location.decode("ascii").removesuffix("\n").removesuffix("\r")
    raise ValueError("Too many media pointers")
