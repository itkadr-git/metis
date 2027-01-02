"""Application-scoped ownership of authorized Gemini Web sessions."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import shutdown
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.scheduling.task_shutdown import DATABASE_TASK_STOP_GRACE_SECONDS
from app.core.utils.shared_future import wait_on_shared_future
from app.modules.model_sources.gemini_mapping import GeminiImageOperation
from app.modules.model_sources.gemini_web_text import GeminiWebScope
from app.modules.proxy.gemini_web_sessions import (
    GeminiWebAuthorize,
    GeminiWebGrant,
    GeminiWebSessions,
    ManagedWebClient,
)

logger = logging.getLogger(__name__)
_SWEEP_SECONDS = 60.0


@dataclass(frozen=True, slots=True, repr=False)
class GeminiWebPolicy:
    resolve_grant: Callable[[ManagedWebClient], GeminiWebGrant | None]
    authorize: GeminiWebAuthorize
    confirm_unmetered: Callable[[GeminiWebScope, GeminiImageOperation], Awaitable[bool]]
    clock: Clock = REAL_CLOCK
    scheduler: Scheduler = REAL_SCHEDULER


class GeminiWebLifespan:
    def __init__(self, policy: GeminiWebPolicy, session_factory: Callable[[], AsyncSession]) -> None:
        self._scheduler = policy.scheduler
        self._stop = asyncio.Event()
        self.sessions = GeminiWebSessions(
            session_factory,
            resolve_grant=policy.resolve_grant,
            authorize=policy.authorize,
            confirm_unmetered=policy.confirm_unmetered,
            admission_open=self._admission_open,
            clock=policy.clock,
            scheduler=policy.scheduler,
        )
        self._sweeper = self._scheduler.create_task(self._sweep(), name="gemini-web-sweep")
        self._closing: asyncio.Task[None] | None = None

    def _admission_open(self) -> bool:
        return not self._stop.is_set() and not shutdown.is_draining()

    async def _sweep(self) -> None:
        failed = False
        while not self._stop.is_set():
            try:
                await self._scheduler.wait_for(self._stop.wait(), timeout=_SWEEP_SECONDS)
            except TimeoutError:
                if self._stop.is_set():
                    return
                try:
                    await self.sessions.sweep_expired()
                except Exception:
                    if not failed:
                        logger.warning("Gemini Web session sweep failed")
                    failed = True
                else:
                    failed = False

    def stop_admission(self) -> None:
        self._stop.set()

    async def _close(self) -> None:
        try:
            await self.sessions.aclose()
        finally:
            await wait_on_shared_future(self._sweeper)

    @staticmethod
    def _observe_close(task: asyncio.Task[None]) -> None:
        if task.cancelled() or task.exception() is not None:
            logger.warning("Gemini Web session shutdown failed")

    async def stop(self) -> bool:
        self.stop_admission()
        if self._closing is None:
            self._closing = self._scheduler.create_task(self._close(), name="gemini-web-shutdown")
            shutdown.track_http_client_close(self._closing)
            self._closing.add_done_callback(self._observe_close)
        remaining = shutdown.remaining_drain_timeout_seconds()
        budget = DATABASE_TASK_STOP_GRACE_SECONDS
        if remaining is not None:
            budget = min(budget, remaining)
        done, _ = await self._scheduler.wait({self._closing}, timeout=budget)
        if self._closing not in done:
            logger.warning("Gemini Web session shutdown exceeded its drain allowance")
            return False
        return not self._closing.cancelled() and self._closing.exception() is None
