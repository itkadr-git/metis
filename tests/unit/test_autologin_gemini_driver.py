"""Driver tests for the Gemini (Google) sign-in over a fake browser."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.driver import AttemptFailed, AttemptParked
from app.modules.autologin.local.gemini_driver import GeminiSignInDriver
from app.modules.autologin.local.gemini_screens import FAIL_MSG
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot
from app.modules.autologin.local.store import LocalAutologinStore

pytestmark = pytest.mark.unit

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth?client_id=x&state=s&code_challenge=c"
AUTHCODE_URL = "https://codeassist.google.com/authcode?code=4%2Fabc"
AUTH_CODE = "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345"

EMAIL_PAGE = PageSnapshot(
    url="https://accounts.google.com/o/oauth2/v2/auth",
    text="Sign in. Use your Google Account",
    ready="complete",
    inputs=(InputSnapshot(type="email", name="email"),),
)
PASSWORD_PAGE = PageSnapshot(
    url="https://accounts.google.com/password",
    text="Welcome",
    ready="complete",
    inputs=(InputSnapshot(type="password", name="password"),),
)
PASSWORD_FILLED_PAGE = PageSnapshot(
    url="https://accounts.google.com/password",
    text="Welcome",
    ready="complete",
    inputs=(InputSnapshot(type="password", name="password", filled=True),),
)
AUTHCODE_PAGE = PageSnapshot(url=AUTHCODE_URL, text="Sign-in code", ready="complete")
VERIFICATION_PAGE = PageSnapshot(
    url="https://accounts.google.com/challenge",
    text="Verify it's you. We sent a code to your email",
    ready="complete",
    inputs=(InputSnapshot(type="tel", name="pin", im="numeric"),),
)
VERIFICATION_FILLED_PAGE = PageSnapshot(
    url="https://accounts.google.com/challenge",
    text="Verify it's you. We sent a code to your email",
    ready="complete",
    inputs=(InputSnapshot(type="tel", name="pin", im="numeric", filled=True),),
)


class FakeBrowser:
    """Walks the Google screens as the driver acts on them."""

    def __init__(self, store: LocalAutologinStore, n: int, *, code: str | None = AUTH_CODE) -> None:
        self._store = store
        self._n = n
        self.page: PageSnapshot = PageSnapshot(url="about:blank", ready="complete")
        self.typed: list[str] = []
        self.code = code
        self.find_calls = 0

    async def snapshot(self) -> PageSnapshot:
        return self.page

    async def goto(self, url: str) -> None:
        assert url == AUTH_URL
        self.page = EMAIL_PAGE

    async def wait_ready(self) -> bool:
        return True

    async def click_texts(self, texts: list[str]) -> bool:
        return False

    async def focus(self, kind: str) -> bool:
        return True

    async def type_text(self, text: str) -> None:
        self.typed.append(text)
        if text == EMAIL:
            self.page = PASSWORD_PAGE
        elif text == PASSWORD:
            self.page = PASSWORD_FILLED_PAGE

    async def submit(self) -> bool:
        if self.page is PASSWORD_FILLED_PAGE:
            self.page = AUTHCODE_PAGE
        return True

    async def key(self, key: str) -> None:
        return None

    async def scroll(self, dy: int) -> None:
        return None

    async def find_auth_code(self) -> str | None:
        self.find_calls += 1
        return self.code

    async def find_oauth_callback(self) -> tuple[str, str] | None:
        return None

    async def click_switch(self, match: str) -> bool:
        return True

    async def click(self, x: int, y: int) -> None:
        return None

    async def captcha_click(self, x: int, y: int) -> bool:
        return True

    async def back(self) -> None:
        return None

    async def phone_country(self, info: dict[str, str]) -> dict[str, bool] | None:
        return None

    async def sms_channel(self) -> dict[str, bool]:
        return {"found": False, "checked": False}


class RecordingHandoff:
    def __init__(self) -> None:
        self.submitted: list[str] = []

    def __call__(self, code: str) -> bool:
        self.submitted.append(code)
        return True


def _store(tmp_path) -> LocalAutologinStore:
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    return store


def _record(tmp_path) -> tuple[LocalAutologinStore, int, str]:
    store = _store(tmp_path)
    n = store.create_account(EMAIL, provider="gemini")
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


def _clocks(start: float = 1000.0, *, step_scale: float = 1.0):
    """Clocks that advance by every slept amount, so budgets make progress."""

    state = {"now": start}

    def clock() -> float:
        return state["now"]

    async def sleep(seconds: float) -> None:
        state["now"] += seconds * step_scale

    return clock, sleep


def _driver(store, n, attempt_id, browser, handoff, **kwargs) -> GeminiSignInDriver:
    clock, sleep = _clocks()
    defaults = {"clock": clock, "sleep": sleep}
    defaults.update(kwargs)
    return GeminiSignInDriver(
        store,
        n,
        attempt_id,
        browser,
        submit_code=handoff,
        authorization_url=AUTH_URL,
        **defaults,
    )


@pytest.mark.asyncio
async def test_happy_path_types_credentials_once_and_hands_the_code_over(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    browser = FakeBrowser(store, n)
    handoff = RecordingHandoff()

    await _driver(store, n, attempt_id, browser, handoff).run()

    assert browser.typed == [EMAIL, PASSWORD]
    assert handoff.submitted == [AUTH_CODE]
    state = store.load_state(n)
    # The handoff heartbeat (code_found) is followed by the await_token step.
    assert state["step"] == "await_token"
    # The code value never reaches the attempt state.
    assert AUTH_CODE not in __import__("json").dumps(state)


@pytest.mark.asyncio
async def test_run_without_a_published_url_fails_fast(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    store.heartbeat_attempt(n, attempt_id, step="browser")
    driver = GeminiSignInDriver(
        store, n, attempt_id, FakeBrowser(store, n), submit_code=RecordingHandoff(), authorization_url=""
    )
    with pytest.raises(AttemptFailed) as error:
        await driver.run()
    assert error.value.code == "flow_lost"
    assert error.value.args[0] == FAIL_MSG["flow_lost"]


@pytest.mark.asyncio
async def test_foreign_host_during_focus_fails_before_typing(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)

    class HostileBrowser(FakeBrowser):
        async def focus(self, kind: str) -> bool:
            self.page = PageSnapshot(
                url="https://evil.example/signin", ready="complete", inputs=(InputSnapshot(type="email"),)
            )
            return True

    browser = HostileBrowser(store, n)
    handoff = RecordingHandoff()
    with pytest.raises(AttemptFailed) as error:
        await _driver(store, n, attempt_id, browser, handoff).run()
    assert error.value.code == "focus_lost"
    assert browser.typed == []
    assert handoff.submitted == []


@pytest.mark.asyncio
async def test_wrong_password_fails_terminally_after_one_typing(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)

    class RejectingBrowser(FakeBrowser):
        async def type_text(self, text: str) -> None:
            self.typed.append(text)
            if text == EMAIL:
                self.page = PASSWORD_PAGE
            elif text == PASSWORD:
                self.page = PageSnapshot(
                    url="https://accounts.google.com/password",
                    text="Wrong password. Try again",
                    ready="complete",
                    inputs=(InputSnapshot(type="password", name="password", filled=True),),
                )

    browser = RejectingBrowser(store, n)
    handoff = RecordingHandoff()
    with pytest.raises(AttemptFailed) as error:
        await _driver(store, n, attempt_id, browser, handoff).run()
    assert error.value.code == "bad_password"
    assert error.value.permanent is True
    assert browser.typed == [EMAIL, PASSWORD]


@pytest.mark.asyncio
async def test_verification_code_comes_from_the_owner_inbox(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)

    class InboxBrowser(FakeBrowser):
        async def type_text(self, text: str) -> None:
            self.typed.append(text)
            if text == EMAIL:
                self.page = PASSWORD_PAGE
            elif text == PASSWORD:
                self.page = VERIFICATION_PAGE
            elif text == "246813":
                self.page = VERIFICATION_FILLED_PAGE

        async def submit(self) -> bool:
            if self.page is VERIFICATION_FILLED_PAGE:
                self.page = AUTHCODE_PAGE
            elif self.page is PASSWORD_FILLED_PAGE:
                self.page = VERIFICATION_PAGE
            return True

    store.put_inbox(n, "sms_code", "246813")
    browser = InboxBrowser(store, n)
    handoff = RecordingHandoff()

    await _driver(store, n, attempt_id, browser, handoff).run()

    assert "246813" in browser.typed
    assert handoff.submitted == [AUTH_CODE]
    assert store.load_state(n)["step"] == "await_token"


@pytest.mark.asyncio
async def test_missing_code_page_value_stays_unsubmitted_until_the_grace_ends(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)

    class EmptyBrowser(FakeBrowser):
        async def type_text(self, text: str) -> None:
            self.typed.append(text)
            self.page = AUTHCODE_PAGE

    browser = EmptyBrowser(store, n, code=None)
    handoff = RecordingHandoff()
    clock, sleep = _clocks(step_scale=8.0)

    with pytest.raises(AttemptParked):
        await _driver(store, n, attempt_id, browser, handoff, clock=clock, sleep=sleep).run()
    assert handoff.submitted == []
