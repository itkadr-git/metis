"""Browser driver for the GitHub Copilot automatic sign-in on ``github.com``.

Mirrors :class:`app.modules.autologin.local.driver.LocalSignInDriver` for the
GitHub provider flow over the same :class:`BrowserAutomation` protocol and the
same attempt-ownership store discipline: one heartbeat per loop iteration, a
bounded run budget, and the same owner-wait/park behavior for screens the
automation cannot decide.

The covered path is exactly the Copilot device flow: navigate to
``https://github.com/login/device``, sign in with the stored email/password
(terminal ``bad_password`` on a wrong password, without repeated lockout
attempts), answer TOTP from the stored secret or -- when no secret is stored
or GitHub asks for an SMS code -- from the existing owner SMS-code inbox,
type the device user code, click ``Authorize`` on the consent page, and stop
at the connected confirmation. An already-signed-in profile skips straight to
the code entry. Unknown screens turn into safe ``need_help`` after a grace
period; error and step labels are fixed strings, so no password, TOTP value,
or other secret is ever logged, heartbeated, or persisted in state.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from app.modules.autologin.local import github_screens
from app.modules.autologin.local.driver import AttemptFailed, AttemptParked, BrowserAutomation
from app.modules.autologin.local.screens import PageSnapshot
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore
from app.modules.autologin.local.totp import seconds_left, totp

_RUN_BUDGET_SECONDS = 15 * 60
_OWNER_WAIT_SECONDS = 20 * 60
_PARK_AFTER_SECONDS = 60
_MAX_PAGE_ERRORS = 20

# Focus fallbacks per action field kind: GitHub's identifier input is named
# ``login`` (not ``email``), so every text field degrades to the form's first
# input when the semantic kind is not found.
_FOCUS_KINDS: dict[str, tuple[str, ...]] = {
    "email": ("email", "first"),
    "password": ("password",),
    "code": ("code", "first"),
    "first": ("first",),
}
# Submit-button fallbacks per secret, used when the form's own submit control
# is not found by the browser agent.
_SUBMIT_TEXTS: dict[str, tuple[str, ...]] = {
    "email": github_screens.SIGNIN_BUTTONS,
    "password": github_screens.SIGNIN_BUTTONS,
    "user_code": github_screens.CONTINUE_BUTTONS,
}


class GitHubSignInDriver:
    def __init__(
        self,
        store: LocalAutologinStore,
        n: int,
        attempt_id: str,
        browser: BrowserAutomation,
        user_code: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._n = n
        self._attempt_id = attempt_id
        self._browser = browser
        self._user_code = user_code
        self._clock = clock
        self._wall_clock = wall_clock
        self._sleep = sleep
        self._credentials = store.load_credentials(n)
        self._flow = github_screens.GitHubFlow(totp_available=bool(self._credentials.get("totp_secret")))

    def _heartbeat(self, **fields: Any) -> None:
        if not self._store.heartbeat_attempt(self._n, self._attempt_id, **fields):
            raise LocalAutologinConflictError("Autologin attempt is no longer owned")

    async def run(self) -> None:
        started = self._clock()
        previous = started
        owner_wait = 0.0
        owner_waiting = False
        waiting_since: float | None = None
        page_errors = 0
        while True:
            now = self._clock()
            if owner_waiting:
                owner_wait += now - previous
            previous = now
            if now - started - owner_wait > _RUN_BUDGET_SECONDS:
                raise AttemptFailed("timeout", "Вход GitHub не завершился за 15 минут")
            self._heartbeat()
            try:
                page = await self._browser.snapshot()
            except Exception:
                page_errors += 1
                if page_errors > _MAX_PAGE_ERRORS:
                    raise AttemptFailed("browser_dead", "Окно браузера не отвечает") from None
                await self._sleep(2)
                continue
            page_errors = 0
            action = self._flow.decide(page, now)
            kind = action["do"]
            if kind in ("need", "help"):
                owner_waiting = True
                if waiting_since is None:
                    waiting_since = now
                continued = await self._owner_wait(action, page, now, waiting_since)
                if continued:
                    owner_waiting = False
                    waiting_since = None
                continue
            if owner_waiting:
                self._heartbeat(status="running", step="resumed", clear_error=True)
            owner_waiting = False
            waiting_since = None
            await self._perform(action, page)
            if kind == "await_token":
                return

    async def _owner_wait(
        self, action: github_screens.GitHubAction, page: PageSnapshot, now: float, waiting_since: float
    ) -> bool:
        elapsed = now - waiting_since
        if elapsed > _OWNER_WAIT_SECONDS + _PARK_AFTER_SECONDS:
            raise AttemptParked
        if action["do"] == "need":
            status = "need_sms_code"
            step = "sms_code"
            error = github_screens.NEED_CODE_BAD_MESSAGE if action.get("bad") else github_screens.NEED_CODE_MESSAGE
        else:
            status = "need_help"
            step = action.get("why", "unknown_screen")
            error = github_screens.HELP_RU.get(step)
        if elapsed > _OWNER_WAIT_SECONDS:
            status = "waiting_owner"
            error = None
        self._heartbeat(status=status, step=step, error=error, clear_error=error is None)
        if action["do"] == "need" and await self._consume_owner_input(page, now):
            return True
        await self._sleep(2)
        return False

    async def _consume_owner_input(self, page: PageSnapshot, now: float) -> bool:
        kind = github_screens.classify(page)
        if kind not in ("totp", "sms"):
            return False
        if any(item.filled for item in page.inputs):
            return False
        code = self._store.take_inbox(self._n, "sms_code")
        if not code:
            return False
        self._heartbeat(status="running", step="code_entered", clear_error=True)
        if not await self._type_value(_FOCUS_KINDS["code"], code):
            return False
        await self._sleep(0.6)
        if not await self._browser.submit():
            await self._browser.key("Return")
        self._flow.mark("totp" if kind == "totp" else "sms", now)
        return True

    async def _type_value(self, kinds: Sequence[str], value: str) -> bool:
        await self._browser.wait_ready()
        focused = False
        for kind in kinds:
            if await self._browser.focus(kind):
                focused = True
                break
        if not focused:
            return False
        await self._browser.key("ctrl+a")
        await self._browser.key("BackSpace")
        await self._browser.type_text(value)
        return True

    async def _perform(self, action: github_screens.GitHubAction, page: PageSnapshot) -> None:
        kind = action["do"]
        if kind == "wait":
            await self._sleep(action.get("s", 2))
        elif kind == "goto":
            self._heartbeat(status="running", step=action.get("step", "goto"), clear_error=True)
            await self._browser.goto(action["url"])
            await self._sleep(3)
            await self._browser.wait_ready()
        elif kind == "click":
            self._heartbeat(status="running", step="authorize", clear_error=True)
            await self._browser.wait_ready()
            clicked = await self._browser.click_texts(action.get("texts", []))
            await self._sleep(3 if clicked else 2)
            if clicked:
                await self._browser.wait_ready()
        elif kind == "fill":
            await self._fill(action, page)
        elif kind == "await_token":
            self._heartbeat(status="running", step="await_token")
            return
        elif kind == "fail":
            code = action.get("code", "failed")
            raise AttemptFailed(
                code,
                action.get("msg", "Автоматический вход GitHub не удался"),
                permanent=code in github_screens.PERMANENT,
            )
        else:
            await self._sleep(2)

    async def _fill(self, action: github_screens.GitHubAction, page: PageSnapshot) -> None:
        secret = action.get("secret", "email")
        self._heartbeat(status="running", step=secret, clear_error=True)
        value = await self._secret_value(secret, action.get("fresh_window", False))
        kind = action.get("kind", "code")
        if not await self._type_value(_FOCUS_KINDS.get(kind, _FOCUS_KINDS["code"]), value):
            self._flow.sub = None
            await self._sleep(2)
            return
        if action.get("submit", True):
            await self._sleep(0.6)
            submitted = await self._browser.submit()
            if not submitted:
                submitted = await self._browser.click_texts(list(_SUBMIT_TEXTS.get(secret, ())))
            if not submitted:
                await self._browser.key("Return")
        await self._sleep(2)

    async def _secret_value(self, secret: str, fresh_window: bool) -> str:
        if secret == "user_code":
            return self._user_code
        if secret == "totp":
            if fresh_window:
                left = seconds_left(self._wall_clock())
                if self._flow.totp_retries or left < 4:
                    await self._sleep(left + 1)
            return totp(str(self._credentials.get("totp_secret") or ""), self._wall_clock())
        return str(self._credentials.get(secret) or "")
