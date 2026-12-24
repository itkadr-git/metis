from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

from app.core.config.settings import get_settings
from app.modules.autologin.local.driver import (
    AttemptFailed,
    AttemptParked,
    BrowserAutomation,
    clear_phone_in_browser,
)
from app.modules.autologin.local.grok_worker import (
    GROK_AUTOLOGIN_PROVIDER,
    GROK_BROWSER_HOSTS,
    build_local_grok_attempt_worker,
)
from app.modules.autologin.local.sms_autopilot import TICK as SMS_TICK_SECONDS
from app.modules.autologin.local.sms_autopilot import Autopilot, LocalAccountPort, LocalSmsStore
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore, QueueStartDeferred
from app.modules.autologin.local.worker import build_local_attempt_worker
from app.modules.oauth.service import _oauth_route

logger = logging.getLogger(__name__)

_BROWSER_CLOSE_TIMEOUT_SECONDS = 2.0
_WORKER_STOP_TIMEOUT_SECONDS = 5.0
# One drain claims at most one queued record and examines at most this many
# queue entries (PRINCIPLES.md P2), so a long queue cannot turn a drain into an
# unbounded batch; gate-bounced entries stay queued for the next drain.
_DRAIN_MAX_EXAMINED = 25
# Auto-relogin loop cadence. The manual=False claim's own queue-start gap (90 s)
# bounds the actual attempt rate regardless of this interval.
_RELOGIN_TICK_SECONDS = 60.0


class BrowserWindowNotFound(LookupError):
    pass


class BrowserControlError(Exception):
    pass


class BrowserHandle(Protocol):
    async def screen(self, width: int) -> dict[str, Any]: ...

    async def click(self, x: int, y: int) -> None: ...

    async def reload(self) -> None: ...

    async def back(self) -> None: ...

    async def wait(self) -> None: ...

    async def close(self) -> None: ...


class BrowserFactory(Protocol):
    async def start(
        self,
        n: int,
        attempt_id: str,
        profile_dir: Path,
        *,
        allowed_hosts: Sequence[str] | None = None,
    ) -> BrowserHandle: ...


def _provider_browser_hosts(provider: str) -> tuple[str, ...] | None:
    """The extra navigation hosts one record's provider needs in the browser.

    The default (``openai``) answer is ``None``: the browser agent client then
    keeps its built-in OpenAI sign-in allowlist. A Grok record widens the
    allowlist to its xAI hosts for that attempt only; there is no
    allow-anything mode.
    """

    return GROK_BROWSER_HOSTS if provider == GROK_AUTOLOGIN_PROVIDER else None


class AttemptWorker(Protocol):
    async def run(self) -> None: ...


class ReloginScheduler(Protocol):
    """The enqueue-side auto-relogin scheduler core driven by the relogin loop."""

    async def tick(self) -> Any: ...


@dataclass(slots=True)
class _Attempt:
    n: int
    attempt_id: str
    task: asyncio.Task[None] | None = None
    browser: BrowserHandle | None = None


@dataclass(frozen=True, slots=True)
class QueueDrainReport:
    """Outcome of one bounded queue drain: record numbers and counts only."""

    claimed_n: int | None
    attempt_started: bool
    examined: int
    blocked_n: tuple[int, ...] = ()


class LocalAutologinSupervisor:
    def __init__(
        self,
        store: LocalAutologinStore,
        browser_factory: BrowserFactory | None = None,
        worker_factory: Callable[[int, str, BrowserHandle], AttemptWorker] | None = None,
        sms_pilot: Any = None,
    ) -> None:
        self.store = store
        self._browser_factory = browser_factory
        self._worker_factory = worker_factory
        self._sms_pilot = (
            sms_pilot if sms_pilot is not None else Autopilot(LocalAccountPort(store), LocalSmsStore(store))
        )
        self._sms_task: asyncio.Task[None] | None = None
        self._relogin_task: asyncio.Task[None] | None = None
        self._attempts: dict[int, _Attempt] = {}
        self._resume_at: int | None = None
        self._lock = asyncio.Lock()
        self._accepting = True

    async def reconcile_startup(self) -> bool:
        if self._attempts or self._browser_factory is None:
            return True
        current = self.store.current_attempt()
        if current is not None:
            n = int(current["n"])
            cleanup = getattr(self._browser_factory, "cleanup_stale", None)
            if cleanup is not None and not await cleanup(n):
                logger.warning("Stale autologin browser cleanup failed for record %d", n)
                return False
            if self.store.finish_attempt(n, str(current["attempt_id"]), status="failed", step="cancelled"):
                logger.info("Recovered stale autologin attempt for record %d", n)
        for stale in self.store.stale_active_attempts():
            n = int(stale["n"])
            cleanup = getattr(self._browser_factory, "cleanup_stale", None)
            if cleanup is not None and not await cleanup(n):
                logger.warning("Stale autologin browser cleanup failed for record %d", n)
                return False
            if self.store.finish_attempt(
                n,
                str(stale["attempt_id"]),
                status="failed",
                step="cancelled",
                stale=True,
            ):
                logger.info("Recovered expired autologin state for record %d", n)
        return True

    async def start(self, n: int) -> dict[str, Any]:
        if not self._accepting or self._browser_factory is None:
            raise LocalAutologinConflictError("Internal browser worker is not available")
        claimed = self.store.claim_attempt(n, manual=True)
        self._spawn(n, claimed)
        return claimed

    def _spawn(self, n: int, claimed: dict[str, Any]) -> None:
        attempt = _Attempt(n=n, attempt_id=claimed["attempt_id"])
        self._attempts[n] = attempt
        attempt.task = asyncio.create_task(
            self._run(attempt),
            name=f"local-autologin-{n}-{claimed['attempt_id']}",
        )
        attempt.task.add_done_callback(lambda task: self._settle_early_cancel(attempt, task))

    def _settle_early_cancel(self, attempt: _Attempt, task: asyncio.Task[None]) -> None:
        # Cancellation before the first coroutine step skips _run's finally block.
        if task.cancelled() and self._attempts.get(attempt.n) is attempt:
            self._attempts.pop(attempt.n)
            self._finish_cancelled(attempt)

    def _finish_cancelled(self, attempt: _Attempt) -> None:
        self.store.finish_attempt(
            attempt.n,
            attempt.attempt_id,
            status="failed",
            step="cancelled",
            error="Отменено владельцем",
        )

    async def _run(self, attempt: _Attempt) -> None:
        browser: BrowserHandle | None = None
        try:
            if self._worker_factory is not None:
                candidate = self._worker_factory(attempt.n, attempt.attempt_id, cast(BrowserHandle, None))
                run_direct = getattr(candidate, "run_direct", None)
                if (
                    run_direct is not None
                    and self.store.heartbeat_attempt(attempt.n, attempt.attempt_id, step="password_sso")
                    and await run_direct()
                ):
                    return
            if not self.store.heartbeat_attempt(attempt.n, attempt.attempt_id, step="browser_start"):
                return
            if self._browser_factory is None:
                raise RuntimeError("Browser factory disappeared")
            browser = await self._browser_factory.start(
                attempt.n,
                attempt.attempt_id,
                self.store.browser_dir(attempt.n) / "profile",
                allowed_hosts=_provider_browser_hosts(self.store.account_provider(attempt.n)),
            )
            attempt.browser = browser
            if not self.store.heartbeat_attempt(attempt.n, attempt.attempt_id, step="browser"):
                return
            if self._worker_factory is not None:
                worker = self._worker_factory(attempt.n, attempt.attempt_id, browser)
                run_browser = getattr(worker, "run_browser", None)
                if run_browser is not None:
                    await run_browser()
                else:
                    await worker.run()
                return
            await browser.wait()
            self.store.finish_attempt(
                attempt.n,
                attempt.attempt_id,
                status="failed",
                step="browser_closed",
                error="BrowserStopped",
            )
        except AttemptParked:
            self.store.finish_attempt(
                attempt.n,
                attempt.attempt_id,
                status="parked",
                step="owner_wait",
            )
        except AttemptFailed as exc:
            self.store.finish_attempt(
                attempt.n,
                attempt.attempt_id,
                status="failed",
                step=exc.code,
                error=str(exc),
                halt=exc.permanent,
            )
        except asyncio.CancelledError:
            self._finish_cancelled(attempt)
            raise
        except Exception as exc:
            self.store.finish_attempt(
                attempt.n,
                attempt.attempt_id,
                status="failed",
                step="browser",
                error=type(exc).__name__,
            )
        finally:
            if browser is not None:
                try:
                    await asyncio.wait_for(browser.close(), timeout=_BROWSER_CLOSE_TIMEOUT_SECONDS)
                except Exception as exc:
                    logger.warning("Local autologin browser close failed: %s", type(exc).__name__)
            async with self._lock:
                current = self._attempts.get(attempt.n)
                if current is attempt:
                    self._attempts.pop(attempt.n, None)

    async def cancel(self, n: int) -> None:
        self.store.remove_from_queue(n)
        async with self._lock:
            attempt = self._attempts.get(n)
        if attempt is None or attempt.task is None:
            return
        attempt.task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(attempt.task), timeout=_WORKER_STOP_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
        except TimeoutError as exc:
            raise BrowserControlError("Browser worker did not stop in time") from exc

    async def drain_queue(self, *, now: float | None = None) -> QueueDrainReport:
        """Claim at most one queued record through the manual=False claim gates.

        The claim is made by :meth:`LocalAutologinStore.claim_attempt` with
        ``manual=False``, so the halt/failure budget, the retry gap, the
        queue-start gap, and the single-active-attempt rule are enforced by the
        store. Blocked records stay queued. After a full blocked page the
        next drain resumes at the first deferred record; a queue-wide start
        delay preserves the current position.
        """
        if not self._accepting or self._browser_factory is None:
            raise LocalAutologinConflictError("Internal browser worker is not available")
        if self.store.current_attempt(now) is not None:
            # Single-active-attempt gate: while any attempt runs, no claim can
            # pass, so skip the scan instead of bouncing every entry.
            return QueueDrainReport(claimed_n=None, attempt_started=False, examined=0)
        items = self.store.queue_items()
        start = 0
        if self._resume_at is not None:
            start = next((i for i, item in enumerate(items) if item["n"] == self._resume_at), 0)
        stop = start + _DRAIN_MAX_EXAMINED
        blocked: list[int] = []
        examined = 0
        for item in items[start:stop]:
            examined += 1
            n = int(item["n"])
            try:
                claimed = self.store.claim_attempt(n, manual=False, now=now)
            except QueueStartDeferred:
                blocked.append(n)
                break
            except (LocalAutologinConflictError, LookupError, ValueError):
                blocked.append(n)
                continue
            self._resume_at = None
            self._spawn(n, claimed)
            logger.info("Auto-relogin queue started autologin record %d", n)
            return QueueDrainReport(
                claimed_n=n,
                attempt_started=True,
                examined=examined,
                blocked_n=tuple(blocked),
            )
        else:
            self._resume_at = int(items[stop]["n"]) if stop < len(items) else None
        return QueueDrainReport(
            claimed_n=None,
            attempt_started=False,
            examined=examined,
            blocked_n=tuple(blocked),
        )

    def start_relogin_scheduler(
        self,
        scheduler: ReloginScheduler,
        *,
        interval: float = _RELOGIN_TICK_SECONDS,
    ) -> bool:
        """Own the single auto-relogin loop (scheduler tick + queue drain).

        Returns ``False`` — without starting anything — when this supervisor
        cannot run browsers at all; the loop then only ever bounce on the
        missing factory.
        """
        if self._browser_factory is None:
            logger.info("Auto-relogin loop disabled: internal browser factory is not configured")
            return False
        if self._relogin_task is None or self._relogin_task.done():
            self._relogin_task = asyncio.create_task(
                self._run_relogin(scheduler, interval),
                name="local-autologin-relogin-scheduler",
            )
        return True

    async def _run_relogin(self, scheduler: ReloginScheduler, interval: float) -> None:
        while True:
            try:
                await scheduler.tick()
                await self.drain_queue()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Auto-relogin tick failed: %s", type(exc).__name__)
            await asyncio.sleep(interval)

    def has_browser(self, n: int) -> bool:
        attempt = self._attempts.get(n)
        return bool(attempt and attempt.browser is not None and attempt.task is not None and not attempt.task.done())

    def _browser(self, n: int) -> BrowserHandle:
        if not self.has_browser(n):
            raise BrowserWindowNotFound("Browser window not available")
        browser = self._attempts[n].browser
        if browser is None:
            raise BrowserWindowNotFound("Browser window not available")
        return browser

    async def screen(self, n: int, width: int) -> dict[str, Any]:
        if not 480 <= width <= 1280:
            raise ValueError("Invalid screenshot width")
        try:
            return await self._browser(n).screen(width)
        except BrowserWindowNotFound:
            raise
        except Exception as exc:
            raise BrowserControlError("Browser screenshot failed") from exc

    async def click(self, n: int, x: int, y: int) -> None:
        if not 0 <= x < 1280 or not 0 <= y < 800:
            raise ValueError("Click coordinates are outside the browser viewport")
        await self._control(n, "click", x, y)

    async def reload(self, n: int) -> None:
        await self._control(n, "reload")

    async def back(self, n: int) -> None:
        await self._control(n, "back")

    async def clear_phone(self, n: int) -> None:
        try:
            await clear_phone_in_browser(cast(BrowserAutomation, self._browser(n)))
        except BrowserWindowNotFound:
            raise
        except Exception as exc:
            raise BrowserControlError("Browser clear phone failed") from exc

    async def _control(self, n: int, operation: str, *args: int) -> None:
        try:
            await getattr(self._browser(n), operation)(*args)
        except BrowserWindowNotFound:
            raise
        except Exception as exc:
            raise BrowserControlError(f"Browser {operation} failed") from exc

    def start_autopilot(self) -> None:
        if self._sms_task is None or self._sms_task.done():
            self._sms_task = asyncio.create_task(self._run_autopilot(), name="local-autologin-sms-autopilot")

    async def _run_autopilot(self) -> None:
        while True:
            try:
                await self._sms_pilot.tick()
            except Exception as exc:
                logger.warning("Local SMS autopilot tick failed: %s", type(exc).__name__)
            await asyncio.sleep(SMS_TICK_SECONDS)

    async def close(self) -> None:
        self._accepting = False
        # Stop the auto-relogin loop first: a queued drain must not race the
        # SMS loop stop or the worker cancellation below.
        if self._relogin_task is not None:
            self._relogin_task.cancel()
            await asyncio.gather(self._relogin_task, return_exceptions=True)
            self._relogin_task = None
        if self._sms_task is not None:
            self._sms_task.cancel()
            await asyncio.gather(self._sms_task, return_exceptions=True)
            self._sms_task = None
        async with self._lock:
            attempts = list(self._attempts.values())
        for attempt in attempts:
            try:
                await self.cancel(attempt.n)
            except BrowserControlError as exc:
                logger.warning("Local autologin worker shutdown failed: %s", exc)


_supervisor: LocalAutologinSupervisor | None = None


def get_local_autologin_supervisor() -> LocalAutologinSupervisor:
    global _supervisor
    if _supervisor is None:
        settings = get_settings()
        store = LocalAutologinStore.from_settings()
        image = settings.autologin_browser_image
        network = settings.autologin_browser_network
        browser_factory: BrowserFactory | None = None
        worker_factory: Callable[[int, str, BrowserHandle], AttemptWorker] | None = None
        if image and network:
            from app.modules.autologin.local.launcher import ChromiumBrowserFactory

            host_data_root = settings.autologin_browser_host_data_root
            browser_factory = ChromiumBrowserFactory(
                image,
                network=network,
                runtime_data_root=store.root.parent,
                host_data_root=Path(host_data_root) if host_data_root else None,
                captcha_key=store.yescaptcha_key,
            )

            def worker_factory(n: int, attempt_id: str, browser: BrowserHandle) -> AttemptWorker:
                provider = store.account_provider(n)
                if provider == GROK_AUTOLOGIN_PROVIDER:
                    return build_local_grok_attempt_worker(
                        store,
                        n,
                        attempt_id,
                        cast(BrowserAutomation, browser),
                        route_resolver=_oauth_route,
                        allow_direct_egress=True,
                    )
                if provider != "openai":
                    raise ValueError("Unknown autologin record provider")
                return build_local_attempt_worker(
                    store,
                    n,
                    attempt_id,
                    cast(BrowserAutomation, browser),
                    route_resolver=_oauth_route,
                    allow_direct_egress=True,
                )

        _supervisor = LocalAutologinSupervisor(store, browser_factory, worker_factory)
    return _supervisor


async def close_local_autologin_supervisor() -> None:
    global _supervisor
    current = _supervisor
    _supervisor = None
    if current is not None:
        await current.close()
