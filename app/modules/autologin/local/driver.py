from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from app.modules.autologin.local import screens
from app.modules.autologin.local.countries import parse_phone
from app.modules.autologin.local.screens import Action, PageSnapshot
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore
from app.modules.autologin.local.totp import seconds_left, totp

_RUN_BUDGET_SECONDS = 15 * 60
_OWNER_WAIT_SECONDS = 20 * 60
_PARK_AFTER_SECONDS = 60
_MAX_PAGE_ERRORS = 20


class AttemptFailed(Exception):
    def __init__(self, code: str, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.permanent = permanent


class AttemptParked(Exception):
    pass


class BrowserAutomation(Protocol):
    async def snapshot(self) -> PageSnapshot: ...

    async def goto(self, url: str) -> None: ...

    async def wait_ready(self) -> bool: ...

    async def click_texts(self, texts: list[str]) -> bool: ...

    async def focus(self, kind: str) -> bool: ...

    async def type_text(self, text: str) -> None: ...

    async def submit(self) -> bool: ...

    async def key(self, key: str) -> None: ...

    async def scroll(self, dy: int) -> None: ...

    async def click_switch(self, match: str) -> bool: ...

    async def click(self, x: int, y: int) -> None: ...

    async def captcha_click(self, x: int, y: int) -> bool: ...

    async def back(self) -> None: ...

    async def find_auth_code(self) -> str | None: ...

    async def find_oauth_callback(self) -> tuple[str, str] | None: ...

    async def phone_country(self, info: dict[str, str]) -> dict[str, bool] | None: ...

    async def sms_channel(self) -> dict[str, bool]: ...


class LocalSignInDriver:
    def __init__(
        self,
        store: LocalAutologinStore,
        n: int,
        attempt_id: str,
        browser: BrowserAutomation,
        device_code: str,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._n = n
        self._attempt_id = attempt_id
        self._browser = browser
        self._device_code = device_code
        self._clock = clock
        self._wall_clock = wall_clock
        self._sleep = sleep
        self._credentials = store.load_credentials(n)
        self._flow = screens.Flow()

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
                raise AttemptFailed("timeout", "Вход не завершился за 15 минут")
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

    async def _owner_wait(self, action: Action, page: PageSnapshot, now: float, waiting_since: float) -> bool:
        elapsed = now - waiting_since
        if elapsed > _OWNER_WAIT_SECONDS + _PARK_AFTER_SECONDS:
            raise AttemptParked
        if action["do"] == "need":
            what = action.get("what", "phone")
            status = "need_phone" if what == "phone" else "need_sms_code"
            step = what
            error = "Значение не принято, введите ещё раз" if action.get("bad") else None
        else:
            status = "need_help"
            step = action.get("why", "unknown_screen")
            error = screens.HELP_RU.get(step)
        if elapsed > _OWNER_WAIT_SECONDS:
            status = "waiting_owner"
            error = None
        self._heartbeat(status=status, step=step, error=error, clear_error=error is None)
        if action["do"] == "need" and await self._consume_owner_input(action, page, now):
            return True
        await self._sleep(2)
        return False

    async def _consume_owner_input(self, action: Action, page: PageSnapshot, now: float) -> bool:
        what = action.get("what", "phone")
        page_kind = screens.classify(page)
        if page_kind not in {"phone", "sms"}:
            return False
        replacement = self._store.take_inbox(self._n, "phone_replace")
        if replacement:
            country = self._store.take_inbox(self._n, "country")
            if await self._enter_phone(replacement, country, replace=page_kind != "phone"):
                self._flow.mark("phone", now)
                return True
            return False
        if any(item.filled for item in page.inputs):
            return False
        if what == "phone" and page_kind == "phone":
            phone = self._store.take_inbox(self._n, "phone")
            if phone:
                country = self._store.take_inbox(self._n, "country")
                if await self._enter_phone(phone, country, replace=False):
                    self._flow.mark("phone", now)
                    return True
        if what == "sms_code" and page_kind == "sms":
            code = self._store.take_inbox(self._n, "sms_code")
            if code:
                self._heartbeat(status="running", step="sms_code_entered", clear_error=True)
                if await self._type_and_submit("code", code):
                    self._flow.mark("sms", now)
                    return True
        return False

    async def _enter_phone(self, raw: str, country: str | None, *, replace: bool) -> bool:
        try:
            info = parse_phone(raw, country)
        except ValueError:
            return False
        if replace and not await to_phone_page(self._browser):
            self._heartbeat(
                status="need_help",
                step="phone_page_not_reached",
                error=screens.HELP_RU["phone_page_not_reached"],
            )
            return False
        self._heartbeat(status="running", step="phone_country", clear_error=True)
        selected = await self._browser.phone_country(info)
        if selected is not None and not selected.get("ok"):
            self._heartbeat(
                status="need_help",
                step="country_not_set",
                error=screens.HELP_RU["country_not_set"].replace("{c}", f"{info['name_ru']} (+{info['dial']})"),
            )
            return False
        value = info["national"] if selected is not None else info["e164"]
        self._heartbeat(status="running", step="phone_entered", clear_error=True)
        if not await self._type_value("phone", value):
            return False
        channel = await self._browser.sms_channel()
        if channel.get("found") and not channel.get("checked"):
            self._heartbeat(
                status="need_help",
                step="sms_channel_not_set",
                error=screens.HELP_RU["sms_channel_not_set"],
            )
            return False
        await self._sleep(0.6)
        if not await self._browser.submit():
            await self._browser.key("Return")
        return True

    async def _type_value(self, kind: str, value: str) -> bool:
        await self._browser.wait_ready()
        if not await self._browser.focus(kind):
            return False
        await self._browser.key("ctrl+a")
        await self._browser.key("BackSpace")
        await self._browser.type_text(value)
        return True

    async def _type_and_submit(self, kind: str, value: str) -> bool:
        if not await self._type_value(kind, value):
            return False
        await self._sleep(0.6)
        if not await self._browser.submit():
            await self._browser.key("Return")
        return True

    async def _perform(self, action: Action, page: PageSnapshot) -> None:
        kind = action["do"]
        if kind == "wait":
            await self._sleep(action.get("s", 2))
        elif kind == "goto":
            self._heartbeat(status="running", step=action.get("step", "goto"), clear_error=True)
            await self._browser.goto(action["url"])
            await self._sleep(3)
            await self._browser.wait_ready()
        elif kind == "click":
            await self._click(action.get("texts", []))
        elif kind == "choose_account":
            await self._choose_account(page)
        elif kind == "scroll":
            self._heartbeat(status="running", step="settings")
            await self._browser.scroll(action.get("dy", 900))
            await self._sleep(1.5)
        elif kind == "switch":
            self._heartbeat(status="running", step="settings")
            await self._browser.click_switch(action.get("match", "device code"))
            await self._sleep(2)
        elif kind == "fill":
            await self._fill(action, page)
        elif kind == "captcha":
            self._heartbeat(status="running", step="captcha")
            await self._browser.captcha_click(action["x"], action["y"])
            await self._sleep(5)
        elif kind == "await_token":
            self._heartbeat(status="running", step="await_token")
            return
        elif kind == "fail":
            code = action.get("code", "failed")
            raise AttemptFailed(
                code,
                action.get("msg", "Автоматический вход не удался"),
                permanent=code in screens.PERMANENT,
            )
        else:
            await self._sleep(2)

    async def _click(self, texts: list[str]) -> None:
        self._heartbeat(status="running", step="click")
        await self._browser.wait_ready()
        clicked = await self._browser.click_texts(texts)
        await self._sleep(3 if clicked else 2)
        if clicked:
            await self._browser.wait_ready()

    async def _choose_account(self, page: PageSnapshot) -> None:
        self._heartbeat(status="running", step="choose_account")
        email = str(self._credentials.get("email") or "").strip().lower()
        tile = next(
            (button for button in page.buttons if email and email in button.lower() and "remove" not in button.lower()),
            None,
        )
        await self._browser.click_texts([tile] if tile else ["Use another account", "Использовать другой аккаунт"])
        await self._sleep(3)
        await self._browser.wait_ready()

    async def _fill(self, action: Action, page: PageSnapshot) -> None:
        secret = action.get("secret", "email")
        self._heartbeat(status="running", step=secret)
        value = await self._secret_value(secret, action.get("fresh_window", False))
        field = action.get("kind", "code")
        if secret == "device_code" and len(page.inputs) > 1:
            value = value.replace("-", "")
            field = "first"
        if not await self._type_value(field, value):
            self._flow.sub = None
            await self._sleep(2)
            return
        if action.get("submit", True):
            await self._sleep(0.6)
            submitted = False
            if secret == "device_code":
                submitted = await self._browser.click_texts(["Continue", "Продолжить", "Submit", "Подтвердить"])
            if not submitted:
                submitted = await self._browser.submit()
            if not submitted:
                await self._browser.key("Return")
        await self._sleep(2)

    async def _secret_value(self, secret: str, fresh_window: bool) -> str:
        if secret == "device_code":
            return self._device_code
        if secret == "totp":
            if fresh_window:
                left = seconds_left(self._wall_clock())
                if self._flow.totp_retries or left < 4:
                    await self._sleep(left + 1)
            return totp(str(self._credentials.get("totp_secret") or ""), self._wall_clock())
        return str(self._credentials.get(secret) or "")


async def to_phone_page(
    browser: BrowserAutomation,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    wait_seconds: float = 15,
) -> bool:
    if screens.classify(await browser.snapshot()) == "phone":
        return True
    started = clock()
    opened_directly = False
    await browser.back()
    while clock() - started < wait_seconds:
        await sleep(1)
        try:
            if screens.classify(await browser.snapshot()) == "phone":
                return True
        except Exception:
            pass
        if not opened_directly and clock() - started >= wait_seconds / 2:
            opened_directly = True
            await browser.goto("https://auth.openai.com/add-phone")
    return False


async def clear_phone_in_browser(
    browser: BrowserAutomation,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> bool:
    if not await to_phone_page(browser, clock=clock, sleep=sleep):
        raise RuntimeError("Phone page not reached")
    await browser.wait_ready()
    if not await browser.focus("phone"):
        raise RuntimeError("Phone field not found")
    await browser.key("ctrl+a")
    await browser.key("BackSpace")
    page = await browser.snapshot()
    return not any(item.filled for item in page.inputs)
