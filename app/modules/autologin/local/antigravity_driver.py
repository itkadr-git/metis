"""Browser driver for the Antigravity automatic sign-in over the loopback callback.

A thin subclass of :class:`app.modules.autologin.local.gemini_driver.GeminiSignInDriver`
for the Antigravity provider flow: the whole Google sign-in walk (navigation
to the attempt's authorization URL, email/password, account chooser, two-factor
and email verification, consent, owner-wait behavior, heartbeat/ownership
discipline, the post-focus host+input recheck, terminal wrong-password
handling) is the shared driver's own. Only the completion step differs: the
authorization completes on the pinned loopback callback address, so the
driver reads the ``(code, state)`` pair through the browser client's narrow
``find_oauth_callback`` seam and hands the pair to the attempt-local flow
adapter. No code, state, or token value is typed, logged, heartbeated, or
persisted anywhere.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from app.modules.autologin.local import antigravity_screens, gemini_screens
from app.modules.autologin.local.antigravity_screens import AntigravityFlow
from app.modules.autologin.local.driver import BrowserAutomation
from app.modules.autologin.local.gemini_driver import GeminiSignInDriver
from app.modules.autologin.local.store import LocalAutologinStore


class AntigravitySignInDriver(GeminiSignInDriver):
    """The Google sign-in driver whose completion is the loopback callback."""

    def __init__(
        self,
        store: LocalAutologinStore,
        n: int,
        attempt_id: str,
        browser: BrowserAutomation,
        *,
        submit_code: Callable[[str, str], bool],
        authorization_url: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        super().__init__(
            store,
            n,
            attempt_id,
            browser,
            submit_code=submit_code,
            authorization_url=authorization_url,
            clock=clock,
            wall_clock=wall_clock,
            sleep=sleep,
        )

    def _make_flow(self, authorization_url: str) -> gemini_screens.GeminiFlow:
        return AntigravityFlow(
            authorization_url,
            totp_available=bool(self._credentials.get("totp_secret")),
            email=str(self._credentials.get("email") or ""),
        )

    async def _submit_auth_code(self, flow: gemini_screens.GeminiFlow, page) -> None:
        """Hand the loopback callback's ``(code, state)`` pair to the adapter.

        The pair is read through the narrow ``find_oauth_callback`` seam
        (which re-parses the match into exactly the pinned callback with
        strictly shaped values and never logs), confirmed to be on the
        callback page, and handed over exactly once; the screen keeps
        retrying until the flow's own grace period turns it into owner help.
        """

        if not antigravity_screens.is_callback_completion_url(page.url):
            await self._sleep(2)
            return
        try:
            found = await self._browser.find_oauth_callback()
        except Exception:
            await self._sleep(2)
            return
        if found is None:
            await self._sleep(2)
            return
        code, state = found
        if not self._submit_code(code, state):
            await self._sleep(2)
            return
        flow.mark_code(self._clock())
        self._heartbeat(status="running", step="code_found", clear_error=True)
