"""Per-application Cursor approvals. SDK waiting never owns a database session."""

from __future__ import annotations

import asyncio
import math
import secrets
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from app.core import shutdown
from app.core.clients import cursor_browser as sdk
from app.core.exceptions import (
    DashboardConflictError,
    DashboardNotFoundError,
    DashboardServiceUnavailableError,
    DashboardUpstreamError,
)
from app.core.utils.shared_future import _await_cleanup_deferring_cancellation, wait_on_shared_future

_MAX_FLOWS = 4
_START_TIMEOUT = 10.0


def _unknown() -> DashboardNotFoundError:
    return DashboardNotFoundError("Cursor login expired or unavailable", code="cursor_flow_not_found")


def _failed() -> DashboardUpstreamError:
    return DashboardUpstreamError("Cursor login failed", code="cursor_login_failed")


def _unavailable() -> DashboardServiceUnavailableError:
    return DashboardServiceUnavailableError("Cursor browser login is unavailable", code="cursor_login_unavailable")


@dataclass(slots=True, repr=False)
class _Attempt:
    owner: bytes
    deadline: float
    link: asyncio.Future[str | None]
    expiry: asyncio.TimerHandle
    worker: asyncio.Task[None] | None = None
    grant: sdk.PersonalGrant | None = None
    unavailable: bool = False
    failed: bool = False
    claimed: bool = False
    writing: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class ApprovalLink:
    flow_id: str
    url: str
    seconds: int


@dataclass(frozen=True, slots=True)
class ApprovalClaim:
    api_key: str = field(repr=False)
    before_write: Callable[[], None] = field(repr=False)


class CursorApprovals:
    """One event-loop owner. State transitions run synchronously between awaits."""

    def __init__(self, *, lifetime: float = 180.0) -> None:
        self._lifetime = lifetime
        self._attempts: dict[str, _Attempt] = {}
        self._workers: set[asyncio.Task[None]] = set()
        self._closed = False

    def _discard(self, flow_id: str) -> None:
        attempt = self._attempts.pop(flow_id, None)
        if attempt is None:
            return
        attempt.expiry.cancel()
        attempt.grant = None
        if not attempt.link.done():
            attempt.link.set_result(None)
        if attempt.worker is not None and not attempt.worker.done():
            attempt.worker.cancel()

    async def _run(self, attempt: _Attempt) -> None:
        def announce(url: str) -> None:
            if attempt.link.done():
                raise sdk.CursorLoginFailed()
            attempt.link.set_result(sdk.approval_url(url))

        try:
            grant = await sdk.login(announce)
            if not attempt.link.done() or attempt.expiry.cancelled():
                raise sdk.CursorLoginFailed()
            attempt.grant = grant
        except sdk.CursorLoginUnavailable:
            attempt.unavailable = True
        except Exception:
            attempt.failed = True
        finally:
            if not attempt.link.done():
                attempt.link.set_result(None)

    async def start(self, owner: bytes) -> ApprovalLink:
        if self._closed or shutdown.is_draining() or not shutdown.is_control_plane_task_admission_open():
            raise _unavailable()
        if (
            len(self._attempts) >= _MAX_FLOWS
            or len(self._workers) >= _MAX_FLOWS
            or any(flow.owner == owner for flow in self._attempts.values())
        ):
            raise DashboardConflictError("Cursor login is already pending or at capacity", code="cursor_login_busy")
        loop = asyncio.get_running_loop()
        flow_id = secrets.token_urlsafe(32)
        deadline = loop.time() + self._lifetime
        attempt = _Attempt(owner, deadline, loop.create_future(), loop.call_at(deadline, self._discard, flow_id))
        self._attempts[flow_id] = attempt
        task = asyncio.create_task(self._run(attempt), name="cursor-browser-approval")
        attempt.worker = task
        self._workers.add(task)
        task.add_done_callback(self._workers.discard)
        try:
            try:
                url = await wait_on_shared_future(attempt.link, timeout=_START_TIMEOUT)
            except TimeoutError:
                raise _unavailable() from None
            if attempt.unavailable:
                raise _unavailable()
            if url is None or attempt.failed:
                raise _failed()
            self._get(owner, flow_id)
            return ApprovalLink(flow_id, url, max(1, math.ceil(deadline - loop.time())))
        except BaseException:
            self._discard(flow_id)
            await _await_cleanup_deferring_cancellation(asyncio.gather(task, return_exceptions=True))
            raise

    def _get(self, owner: bytes, flow_id: str) -> _Attempt:
        attempt = self._attempts.get(flow_id)
        if attempt is None or attempt.owner != owner:
            raise _unknown()
        if not attempt.writing and (attempt.deadline <= asyncio.get_running_loop().time() or self._closed):
            self._discard(flow_id)
            raise _unknown()
        return attempt

    async def cancel(self, owner: bytes, flow_id: str) -> None:
        attempt = self._get(owner, flow_id)
        if attempt.writing:
            raise _unknown()
        self._discard(flow_id)
        if attempt.worker is not None:
            if cancellation := await _await_cleanup_deferring_cancellation(
                asyncio.gather(attempt.worker, return_exceptions=True)
            ):
                raise cancellation

    @asynccontextmanager
    async def claim(self, owner: bytes, flow_id: str) -> AsyncGenerator[ApprovalClaim | None]:
        attempt = self._get(owner, flow_id)
        if attempt.failed or attempt.unavailable:
            self._discard(flow_id)
            raise _unavailable() if attempt.unavailable else _failed()
        if attempt.claimed or attempt.grant is None:
            yield None
            return
        attempt.claimed = True
        grant, attempt.grant = attempt.grant, None

        def before_write() -> None:
            current = self._get(owner, flow_id)
            if current is not attempt or self._closed or shutdown.is_shutdown_committed():
                raise _unknown()
            if grant.expires_at_ms <= time.time() * 1000:
                raise _unknown()
            attempt.writing = True
            attempt.expiry.cancel()

        try:
            if grant.expires_at_ms <= time.time() * 1000:
                raise _unknown()
            yield ApprovalClaim(grant.api_key, before_write)
        finally:
            self._discard(flow_id)

    async def close(self) -> None:
        self._closed = True
        for flow_id in list(self._attempts):
            self._discard(flow_id)
        if self._workers:
            if cancellation := await _await_cleanup_deferring_cancellation(
                asyncio.gather(*self._workers, return_exceptions=True)
            ):
                raise cancellation
