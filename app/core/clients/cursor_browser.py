"""One short-lived, server-owned invocation of the Cursor browser login SDK."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from app.core.utils.shared_future import _await_cleanup_deferring_cancellation, _await_result_deferring_cancellation

_HELPER = Path("/opt/metis/cursor-login")
_MAX_FRAME = 16_384


class CursorLoginFailed(Exception):
    pass


class CursorLoginUnavailable(CursorLoginFailed):
    pass


@dataclass(frozen=True, slots=True)
class PersonalGrant:
    api_key: str = field(repr=False)
    expires_at_ms: int


def approval_url(value: object) -> str:
    if not isinstance(value, str) or len(value) > 1024 or not value.isascii() or not value.isprintable():
        raise CursorLoginFailed()
    if not value.startswith("https://cursor.com/loginDeepControl?") or re.search(r"[^a-zA-Z0-9._?=&:/-]", value):
        raise CursorLoginFailed()
    try:
        params = dict(parse_qsl(urlsplit(value).query, strict_parsing=True, max_num_fields=4))
    except ValueError:
        raise CursorLoginFailed() from None
    if not (
        params.get("mode") == "login"
        and params.get("redirectTarget") == "sdk"
        and re.fullmatch(r"[A-Za-z0-9_-]{43}", params.get("challenge", ""))
        and re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", params.get("uuid", ""))
    ):
        raise CursorLoginFailed()
    return value


async def _frame(reader: asyncio.StreamReader) -> dict[str, object]:
    try:
        line = await reader.readline()
        if not line.endswith(b"\n") or len(line) > _MAX_FRAME:
            raise CursorLoginFailed()
        data = json.loads(line)
    except (ValueError, RecursionError):
        raise CursorLoginFailed() from None
    if not isinstance(data, dict):
        raise CursorLoginFailed()
    return data


async def _stop(process: asyncio.subprocess.Process) -> None:
    if process.stdin is not None:
        process.stdin.close()
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.terminate()
    try:
        async with asyncio.timeout(1):
            await process.wait()
    except TimeoutError:
        with suppress(ProcessLookupError):
            process.kill()
        # A flooded stdout pipe can pause asyncio's reader and block process.wait().
        async with asyncio.timeout(2):
            if process.stdout is not None:
                while await process.stdout.read(_MAX_FRAME):
                    pass
            await process.wait()


async def login(announce: Callable[[str], None], *, command: tuple[str, ...] | None = None) -> PersonalGrant:
    if command is None:
        if not (_HELPER / "login.mjs").is_file() or not (_HELPER / "node_modules/@cursor/sdk/package.json").is_file():
            raise CursorLoginUnavailable()
        command = (str(_HELPER / "node"), str(_HELPER / "login.mjs"))
    try:
        process, cancellation = await _await_result_deferring_cancellation(
            asyncio.create_subprocess_exec(
                *command,
                env={"HOME": "/nonexistent", "NODE_ENV": "production", "NO_OPEN_BROWSER": "1"},
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=_MAX_FRAME,
            )
        )
    except (OSError, NotImplementedError):
        raise CursorLoginUnavailable() from None
    try:
        if cancellation is not None:
            raise cancellation
        reader = process.stdout
        if reader is None:
            raise CursorLoginFailed()
        first = await _frame(reader)
        if first.keys() != {"verificationUrl"}:
            raise CursorLoginFailed()
        announce(approval_url(first["verificationUrl"]))
        second = await _frame(reader)
        key = second.get("apiKey")
        expiry = second.get("apiKeyExpiresAtMs")
        if not (
            second.keys() == {"apiKey", "apiKeyExpiresAtMs"}
            and isinstance(key, str)
            and re.fullmatch(r"[!-~]{1,8192}", key)
            and type(expiry) is int
            and time.time() * 1000 < expiry <= 8_640_000_000_000_000
        ):
            raise CursorLoginFailed()
        async with asyncio.timeout(3):
            if await reader.read(1) or await process.wait() != 0:
                raise CursorLoginFailed()
        return PersonalGrant(key, expiry)
    finally:
        if cancellation := await _await_cleanup_deferring_cancellation(_stop(process)):
            raise cancellation
