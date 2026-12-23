from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.driver import AttemptFailed, AttemptParked
from app.modules.autologin.local.grok_driver import GrokSignInDriver
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot
from app.modules.autologin.local.store import LocalAutologinStore
from app.modules.autologin.local.totp import totp

pytestmark = pytest.mark.unit

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
SECRET = "JBSWY3DPEHPK3PXP"
USER_CODE = "ABCD-EFGH"
VERIFICATION_URL = "https://accounts.x.ai/device"
# The user code is an operator-facing flow fact (published to the attempt
# state by design); only credentials and derived codes must never appear.
PLAINTEXT_SECRETS = (PASSWORD, SECRET)

BLANK = PageSnapshot(url="about:blank", ready="complete")
DEVICE_PAGE = PageSnapshot(
    url=VERIFICATION_URL,
    text="Enter the device code shown in your terminal",
    ready="complete",
    inputs=(InputSnapshot(name="user_code"),),
)
CONSENT_PAGE = PageSnapshot(
    url="https://accounts.x.ai/authorize",
    text="Grok CLI wants to access your account",
    ready="complete",
    buttons=("Authorize Grok CLI",),
)
DONE_PAGE = PageSnapshot(
    url="https://accounts.x.ai/device/success",
    text="Authorization successful. You can close this window.",
    ready="complete",
)
EMAIL_METHOD_PAGE = PageSnapshot(
    url="https://accounts.x.ai/sign-in",
    text="Log into your account",
    ready="complete",
    buttons=("Login with Google", "Login with 𝕏", "Login with email", "Login with phone"),
)
EMAIL_PAGE = PageSnapshot(
    url="https://accounts.x.ai/sign-in",
    text="Log in with your email",
    ready="complete",
    inputs=(InputSnapshot(type="email", name="email", id="email", ac="email"),),
)
PASSWORD_PAGE = PageSnapshot(
    url="https://accounts.x.ai/sign-in/password",
    text="Enter your password",
    ready="complete",
    inputs=(InputSnapshot(type="password", name="password"),),
)
COMBINED_PAGE = PageSnapshot(
    url="https://accounts.x.ai/sign-in",
    text="Log in with your email. Password",
    ready="complete",
    inputs=(
        InputSnapshot(type="email", name="email", id="email", ac="email", filled=True),
        InputSnapshot(type="password", name="password", id="password", ac="current-password"),
    ),
)
TOTP_PAGE = PageSnapshot(
    url="https://accounts.x.ai/sign-in/two-factor",
    text="Enter the code from your authenticator app (2FA)",
    ready="complete",
    inputs=(InputSnapshot(name="verification_code", ac="one-time-code"),),
)
SIGNIN_PAGES = [BLANK, DEVICE_PAGE, EMAIL_METHOD_PAGE, EMAIL_PAGE, COMBINED_PAGE, CONSENT_PAGE, DONE_PAGE]


class FakeBrowser:
    def __init__(self, pages: list[PageSnapshot], *, loop_last: bool = False) -> None:
        self._pages = list(pages)
        self._loop_last = loop_last
        self._last = pages[-1] if loop_last and pages else None
        self._current: PageSnapshot | None = None
        self.typed: list[str] = []
        self.gotos: list[str] = []
        self.clicked: list[list[str]] = []
        self.focused: list[str] = []
        self.keys: list[str] = []
        self.captcha_clicks = 0

    async def snapshot(self) -> PageSnapshot:
        if not self._pages:
            if self._last is not None:
                self._current = self._last
                return self._last
            raise AssertionError("FakeBrowser ran out of scripted pages")
        self._current = self._pages.pop(0)
        return self._current

    async def goto(self, url: str) -> None:
        self.gotos.append(url)

    async def wait_ready(self) -> bool:
        return True

    async def click_texts(self, texts: list[str]) -> bool:
        self.clicked.append(list(texts))
        return True

    async def focus(self, kind: str) -> bool:
        self.focused.append(kind)
        if self._current is not None:
            self._pages.insert(0, self._current)
        return True

    async def type_text(self, text: str) -> None:
        self.typed.append(text)

    async def type_cdp(self, text: str) -> None:
        self.typed.append(text)

    async def submit(self) -> bool:
        return True

    async def click_switch(self, match: str) -> bool:
        return True

    async def key(self, key: str) -> None:
        self.keys.append(key)

    async def scroll(self, dy: int) -> None:
        return None

    async def click(self, x: int, y: int) -> None:
        return None

    async def captcha_click(self, x: int, y: int) -> bool:
        self.captcha_clicks += 1
        return True

    async def back(self) -> None:
        return None

    async def phone_country(self, info: dict[str, str]) -> dict[str, bool] | None:
        return None

    async def sms_channel(self) -> dict[str, bool]:
        return {"found": False, "checked": False}


def _clocks():
    now = 0.0

    def clock() -> float:
        return now

    async def sleep(seconds: float) -> None:
        await asyncio.sleep(0)
        nonlocal now
        now += seconds

    return clock, sleep


def _store(tmp_path, *, totp_secret: str | None = SECRET) -> tuple[LocalAutologinStore, int, str]:
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account(EMAIL, provider="grok")
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    if totp_secret is not None:
        store.save_credentials(n, totp_secret=totp_secret)
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    store.heartbeat_attempt(n, attempt_id, verification_url=VERIFICATION_URL, user_code=USER_CODE)
    return store, n, attempt_id


# A fixed wall clock makes the TOTP value deterministic across the test.
_WALL = 1_700_000_000.0


def _driver(store: LocalAutologinStore, n: int, attempt_id: str, browser: FakeBrowser) -> GrokSignInDriver:
    clock, sleep = _clocks()
    return GrokSignInDriver(
        store, n, attempt_id, browser, USER_CODE, clock=clock, wall_clock=lambda: _WALL, sleep=sleep
    )


@pytest.mark.asyncio
async def test_full_signin_types_credentials_user_code_and_confirms(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    browser = FakeBrowser(SIGNIN_PAGES)

    await _driver(store, n, attempt_id, browser).run()

    assert browser.gotos == [VERIFICATION_URL]
    assert EMAIL in browser.typed and PASSWORD in browser.typed and USER_CODE.replace("-", "") in browser.typed
    assert any("authorize" in texts[0].lower() for texts in browser.clicked)
    assert store.load_state(n)["step"] == "await_token"


@pytest.mark.asyncio
async def test_signed_in_profile_skips_credentials(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    browser = FakeBrowser([BLANK, DEVICE_PAGE, CONSENT_PAGE, DONE_PAGE])

    await _driver(store, n, attempt_id, browser).run()

    assert PASSWORD not in browser.typed and EMAIL not in browser.typed
    assert USER_CODE.replace("-", "") in browser.typed


@pytest.mark.asyncio
async def test_wrong_password_is_a_permanent_fail_and_password_typed_once(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    bad = PageSnapshot(
        url="https://accounts.x.ai/sign-in/password",
        text="Incorrect password. Try again.",
        ready="complete",
        inputs=(InputSnapshot(type="password", name="password"),),
    )
    browser = FakeBrowser([BLANK, EMAIL_PAGE, PASSWORD_PAGE, bad])

    with pytest.raises(AttemptFailed) as exc_info:
        await _driver(store, n, attempt_id, browser).run()

    assert exc_info.value.permanent is True
    assert exc_info.value.code == "bad_password"
    assert browser.typed.count(PASSWORD) == 1
    store.finish_attempt(n, attempt_id, status="failed", step="bad_password", halt=True)
    assert store.load_state(n)["halt"] is True


@pytest.mark.asyncio
async def test_totp_with_secret_is_answered_with_a_fresh_code(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    browser = FakeBrowser([BLANK, EMAIL_PAGE, PASSWORD_PAGE, TOTP_PAGE, DEVICE_PAGE, CONSENT_PAGE, DONE_PAGE])

    await _driver(store, n, attempt_id, browser).run()

    assert totp(SECRET, _WALL) in browser.typed


class InboxFlowBrowser(FakeBrowser):
    """A browser whose screen switches to the scripted pages once a value is typed."""

    def __init__(self, pages: list[PageSnapshot], trigger: str, after: list[PageSnapshot]) -> None:
        super().__init__(pages)
        self._trigger = trigger
        self._after = list(after)

    async def type_text(self, text: str) -> None:
        await super().type_text(text)
        if text == self._trigger:
            self._pages = list(self._after)

    async def type_cdp(self, text: str) -> None:
        await self.type_text(text)


@pytest.mark.asyncio
async def test_totp_without_secret_waits_for_the_owner_inbox_code(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path, totp_secret=None)
    inbox_code = "421908"
    browser = InboxFlowBrowser(
        [BLANK, EMAIL_PAGE, PASSWORD_PAGE, TOTP_PAGE], inbox_code, [DEVICE_PAGE, CONSENT_PAGE, DONE_PAGE]
    )
    store.put_inbox(n, "sms_code", inbox_code)

    await _driver(store, n, attempt_id, browser).run()

    assert inbox_code in browser.typed
    assert totp(SECRET, _WALL) not in browser.typed


@pytest.mark.asyncio
async def test_heartbeats_and_state_never_carry_secrets(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    browser = FakeBrowser(SIGNIN_PAGES)
    driver = _driver(store, n, attempt_id, browser)
    seen_states: list[dict[str, Any]] = []
    original_heartbeat = driver._heartbeat

    def recording_heartbeat(**fields: Any):
        seen_states.append(dict(fields))
        return original_heartbeat(**fields)

    driver._heartbeat = recording_heartbeat  # type: ignore[method-assign]

    await driver.run()

    rendered = json.dumps(seen_states, ensure_ascii=False) + json.dumps(store.load_state(n), ensure_ascii=False)
    for secret in PLAINTEXT_SECRETS:
        assert secret not in rendered


@pytest.mark.asyncio
async def test_navigation_away_after_focus_blocks_typing(tmp_path) -> None:
    class ForeignFocusBrowser(FakeBrowser):
        async def focus(self, kind: str) -> bool:
            self.focused.append(kind)
            return True

    store, n, attempt_id = _store(tmp_path)
    foreign = PageSnapshot(
        url="https://duckduckgo.com/",
        text="Search",
        ready="complete",
        inputs=(InputSnapshot(type="text", name="q"),),
    )
    browser = ForeignFocusBrowser([BLANK, DEVICE_PAGE, foreign])

    with pytest.raises(AttemptFailed) as exc_info:
        await _driver(store, n, attempt_id, browser).run()

    assert exc_info.value.code == "focus_lost"
    assert browser.typed == []


@pytest.mark.asyncio
async def test_device_form_uses_next_without_native_submit_or_return(tmp_path) -> None:
    class NextBrowser(FakeBrowser):
        async def submit(self) -> bool:
            return False

        async def click_texts(self, texts: list[str]) -> bool:
            self.clicked.append(list(texts))
            return "next" in texts or "authorize" in texts

    store, n, attempt_id = _store(tmp_path)
    browser = NextBrowser([BLANK, DEVICE_PAGE, CONSENT_PAGE, DONE_PAGE])

    await _driver(store, n, attempt_id, browser).run()

    assert browser.typed == [USER_CODE.replace("-", "")]
    assert ["continue", "next", "submit", "продолжить", "подтвердить"] in browser.clicked
    assert any("authorize" in texts for texts in browser.clicked)
    assert "Return" not in browser.keys


@pytest.mark.asyncio
async def test_unavailable_submit_does_not_fall_back_to_return(tmp_path, caplog) -> None:
    class NoSubmitBrowser(FakeBrowser):
        async def submit(self) -> bool:
            return False

        async def click_texts(self, texts: list[str]) -> bool:
            self.clicked.append(list(texts))
            return False

    store, n, attempt_id = _store(tmp_path)
    browser = NoSubmitBrowser([BLANK, DEVICE_PAGE, DEVICE_PAGE])

    with caplog.at_level("WARNING"):
        with pytest.raises(AttemptFailed) as exc_info:
            await _driver(store, n, attempt_id, browser).run()

    assert exc_info.value.code == "submit_unavailable"
    assert "Return" not in browser.keys
    assert "buttons=" in caplog.text
    assert "inputs=" in caplog.text
    assert USER_CODE not in caplog.text
    assert PASSWORD not in caplog.text


@pytest.mark.asyncio
async def test_lost_verification_url_fails_fast_without_navigation(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    state = store.load_state(n)
    state.pop("verification_url", None)
    store.save_state(n, verification_url=None)
    browser = FakeBrowser([BLANK])

    with pytest.raises(AttemptFailed) as exc_info:
        await _driver(store, n, attempt_id, browser).run()

    assert exc_info.value.code == "flow_lost"
    assert browser.gotos == []


@pytest.mark.asyncio
async def test_cloudflare_challenge_parks_without_retyping_the_password(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    captcha = PageSnapshot(
        url="https://accounts.x.ai/sign-in",
        text="Cloudflare. Verify you are human. Complete the verification challenge, then try again.",
        ready="complete",
        inputs=(
            InputSnapshot(type="email", name="email", filled=True),
            InputSnapshot(type="password", name="password", filled=True),
        ),
        buttons=("Login",),
    )
    browser = FakeBrowser([BLANK, DEVICE_PAGE, EMAIL_METHOD_PAGE, EMAIL_PAGE, COMBINED_PAGE, captcha], loop_last=True)

    with pytest.raises(AttemptParked):
        await _driver(store, n, attempt_id, browser).run()

    assert browser.typed.count(PASSWORD) == 1
    assert browser.captcha_clicks == 3
    state = store.load_state(n)
    assert state["state"] == "waiting_owner"
    assert state["step"] == "captcha"
    store.finish_attempt(n, attempt_id, status="parked", step="owner_wait")


@pytest.mark.asyncio
async def test_failed_cloudflare_challenge_does_not_submit_credentials_again(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    failed_captcha = PageSnapshot(
        url="https://accounts.x.ai/sign-in",
        text="Verification failed. Please refresh the page and try again.",
        ready="complete",
        inputs=(
            InputSnapshot(type="email", name="email", filled=True),
            InputSnapshot(type="password", name="password", filled=True),
        ),
        buttons=("Login",),
    )
    browser = FakeBrowser(
        [BLANK, DEVICE_PAGE, EMAIL_METHOD_PAGE, EMAIL_PAGE, COMBINED_PAGE, failed_captcha],
        loop_last=True,
    )

    with pytest.raises(AttemptParked):
        await _driver(store, n, attempt_id, browser).run()

    assert browser.typed.count(PASSWORD) == 1
    assert browser.captcha_clicks == 3
    assert sum("log in" in texts for texts in browser.clicked) == 0
    assert store.load_state(n)["step"] == "captcha"
    store.finish_attempt(n, attempt_id, status="parked", step="owner_wait")


@pytest.mark.asyncio
async def test_unknown_screen_reaches_owner_help_then_parks(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    mystery = PageSnapshot(url="https://accounts.x.ai/mystery", text="Unrecognized page", ready="complete")
    browser = FakeBrowser([BLANK, mystery], loop_last=True)

    with pytest.raises(AttemptParked):
        await _driver(store, n, attempt_id, browser).run()

    state = store.load_state(n)
    assert state["state"] == "waiting_owner"
    store.finish_attempt(n, attempt_id, status="parked", step="owner_wait")
