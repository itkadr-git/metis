from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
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
from app.modules.autologin.local.sms_autopilot import TICK as SMS_TICK_SECONDS
from app.modules.autologin.local.sms_autopilot import Autopilot, LocalAccountPort, LocalSmsStore
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore
from app.modules.autologin.local.worker import build_local_attempt_worker
from app.modules.oauth.service import _oauth_route

logger = logging.getLogger(__name__)

_BROWSER_CLOSE_TIMEOUT_SECONDS = 2.0
_WORKER_STOP_TIMEOUT_SECONDS = 5.0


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
    async def start(self, n: int, attempt_id: str, profile_dir: Path) -> BrowserHandle: ...


class AttemptWorker(Protocol):
    async def run(self) -> None: ...


@dataclass(slots=True)
class _Attempt:
    n: int
    attempt_id: str
    task: asyncio.Task[None] | None = None
    browser: BrowserHandle | None = None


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
        self._attempts: dict[int, _Attempt] = {}
        self._lock = asyncio.Lock()
        self._accepting = True

    async def start(self, n: int) -> dict[str, Any]:
        if not self._accepting or self._browser_factory is None:
            raise LocalAutologinConflictError("Internal browser worker is not available")
        claimed = self.store.claim_attempt(n, manual=True)
        attempt = _Attempt(n=n, attempt_id=claimed["attempt_id"])
        self._attempts[n] = attempt
        attempt.task = asyncio.create_task(
            self._run(attempt),
            name=f"local-autologin-{n}-{claimed['attempt_id']}",
        )
        return claimed

    async def _run(self, attempt: _Attempt) -> None:
        browser: BrowserHandle | None = None
        try:
            if not self.store.heartbeat_attempt(attempt.n, attempt.attempt_id, step="browser_start"):
                return
            if self._browser_factory is None:
                raise RuntimeError("Browser factory disappeared")
            browser = await self._browser_factory.start(
                attempt.n,
                attempt.attempt_id,
                self.store.browser_dir(attempt.n) / "profile",
            )
            attempt.browser = browser
            if not self.store.heartbeat_attempt(attempt.n, attempt.attempt_id, step="browser"):
                return
            if self._worker_factory is not None:
                await self._worker_factory(attempt.n, attempt.attempt_id, browser).run()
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
            self.store.finish_attempt(
                attempt.n,
                attempt.attempt_id,
                status="failed",
                step="cancelled",
                error="Отменено владельцем",
            )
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
            )

            def worker_factory(n: int, attempt_id: str, browser: BrowserHandle) -> AttemptWorker:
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
