from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from app.core.clients.oauth import DeviceCode
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.db.session import get_background_session
from app.dependencies import get_accounts_context
from app.modules.autologin.local.device_flow import LocalDeviceOAuthFlow
from app.modules.autologin.local.driver import BrowserAutomation, LocalSignInDriver
from app.modules.autologin.local.onboarding import LocalAutologinOnboarding
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore


class SignInDriver(Protocol):
    async def run(self) -> None: ...


class DeviceOAuth(Protocol):
    async def start(
        self,
        n: int,
        attempt_id: str,
        *,
        route: ResolvedUpstreamRoute | None = None,
        allow_direct_egress: bool = False,
    ) -> DeviceCode: ...

    async def poll(
        self,
        n: int,
        attempt_id: str,
        device: DeviceCode,
        *,
        route: ResolvedUpstreamRoute | None = None,
        allow_direct_egress: bool = False,
    ) -> bytes: ...


class AttemptWorker:
    def __init__(
        self,
        store: LocalAutologinStore,
        n: int,
        attempt_id: str,
        oauth: DeviceOAuth,
        driver_factory: Callable[[str], SignInDriver],
        onboard: Callable[[bytes], Awaitable[dict[str, Any]]],
        *,
        route: ResolvedUpstreamRoute | None = None,
        route_resolver: Callable[[], Awaitable[ResolvedUpstreamRoute | None]] | None = None,
        allow_direct_egress: bool = False,
    ) -> None:
        self._store = store
        self._n = n
        self._attempt_id = attempt_id
        self._oauth = oauth
        self._driver_factory = driver_factory
        self._onboard = onboard
        self._route = route
        self._route_resolver = route_resolver
        self._allow_direct_egress = allow_direct_egress

    async def run(self) -> None:
        polling: asyncio.Task[bytes] | None = None
        route = self._route
        if route is None and self._route_resolver is not None:
            route = await self._route_resolver()
        allow_direct_egress = self._allow_direct_egress and route is None
        try:
            device = await self._oauth.start(
                self._n,
                self._attempt_id,
                route=route,
                allow_direct_egress=allow_direct_egress,
            )
            polling = asyncio.create_task(
                self._oauth.poll(
                    self._n,
                    self._attempt_id,
                    device,
                    route=route,
                    allow_direct_egress=allow_direct_egress,
                ),
                name=f"local-autologin-oauth-{self._n}-{self._attempt_id}",
            )
            driver = self._driver_factory(device.user_code)
            await driver.run()
            if not self._store.heartbeat_attempt(self._n, self._attempt_id, step="await_token"):
                raise LocalAutologinConflictError("Autologin attempt is no longer owned")
            raw = await polling
            if self._store.current_attempt() != {"n": self._n, "attempt_id": self._attempt_id}:
                raise LocalAutologinConflictError("Autologin attempt is no longer owned")
            await self._onboard(raw)
            if not self._store.finish_attempt(self._n, self._attempt_id, status="done"):
                raise LocalAutologinConflictError("Autologin attempt is no longer owned")
        finally:
            if polling is not None:
                polling.cancel()
                await asyncio.gather(polling, return_exceptions=True)


async def onboard_local_auth(store: LocalAutologinStore, n: int, raw: bytes) -> dict[str, Any]:
    async with get_background_session() as session:
        accounts = get_accounts_context(session).service
        return await LocalAutologinOnboarding(store, accounts).import_auth(n, raw)


def build_local_attempt_worker(
    store: LocalAutologinStore,
    n: int,
    attempt_id: str,
    browser: BrowserAutomation,
    *,
    route: ResolvedUpstreamRoute | None = None,
    route_resolver: Callable[[], Awaitable[ResolvedUpstreamRoute | None]] | None = None,
    allow_direct_egress: bool = False,
) -> AttemptWorker:
    return AttemptWorker(
        store,
        n,
        attempt_id,
        LocalDeviceOAuthFlow(store),
        lambda device_code: LocalSignInDriver(store, n, attempt_id, browser, device_code),
        lambda raw: onboard_local_auth(store, n, raw),
        route=route,
        route_resolver=route_resolver,
        allow_direct_egress=allow_direct_egress,
    )
