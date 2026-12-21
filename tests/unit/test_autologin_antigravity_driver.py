"""Driver tests for the Antigravity (Google) sign-in over a fake browser."""

from __future__ import annotations

import json

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.antigravity_driver import AntigravitySignInDriver
from app.modules.autologin.local.antigravity_screens import is_callback_url
from app.modules.autologin.local.driver import AttemptFailed, AttemptParked
from app.modules.autologin.local.gemini_screens import FAIL_MSG
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot
from app.modules.autologin.local.store import LocalAutologinStore

pytestmark = pytest.mark.unit

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth?client_id=antigravity&state=s&code_challenge=c"
STATE = "a" * 64
AUTH_CODE = "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345"
CALLBACK_URL = f"http://localhost:51121/oauth-callback?state={STATE}&code={AUTH_CODE}"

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
CONSENT_PAGE = PageSnapshot(
    url="https://accounts.google.com/consent",
    text="Antigravity wants to access your Google Account",
    ready="complete",
    buttons=("Cancel", "Continue"),
)
CALLBACK_PAGE = PageSnapshot(url=CALLBACK_URL, text="This site can't be reached", ready="complete")


class FakeBrowser:
    """Walks the standard Google screens into the loopback callback."""

    def __init__(self, *, pair: tuple[str, str] | None = (AUTH_CODE, STATE), error: bool = False) -> None:
        self.page: PageSnapshot = PageSnapshot(url="about:blank", ready="complete")
        self.typed: list[str] = []
        self.pair = pair
        self.error = error
        self.find_calls = 0

    async def snapshot(self) -> PageSnapshot:
        return self.page

    async def goto(self, url: str) -> None:
        assert url == AUTH_URL
        self.page = EMAIL_PAGE

    async def wait_ready(self) -> bool:
        return True

    async def click_texts(self, texts: list[str]) -> bool:
        if self.page is CONSENT_PAGE and any("continue" in text for text in texts):
            self.page = CALLBACK_PAGE
            return True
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
            self.page = CONSENT_PAGE
        return True

    async def key(self, key: str) -> None:
        return None

    async def scroll(self, dy: int) -> None:
        return None

    async def find_auth_code(self) -> str | None:
        raise AssertionError("Antigravity must use its pinned callback")

    async def find_oauth_callback(self) -> tuple[str, str] | None:
        self.find_calls += 1
        if self.error:
            raise RuntimeError("browser control failure")
        return self.pair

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
        self.submitted: list[tuple[str, str]] = []

    def __call__(self, code: str, state: str) -> bool:
        self.submitted.append((code, state))
        return True


def _record(tmp_path) -> tuple[LocalAutologinStore, int, str]:
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account(EMAIL, provider="antigravity")
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


def _clocks(start: float = 1000.0, *, step_scale: float = 1.0):
    state = {"now": start}

    def clock() -> float:
        return state["now"]

    async def sleep(seconds: float) -> None:
        state["now"] += seconds * step_scale

    return clock, sleep


def _driver(store, n, attempt_id, browser, handoff, **kwargs) -> AntigravitySignInDriver:
    clock, sleep = _clocks()
    defaults = {"clock": clock, "sleep": sleep}
    defaults.update(kwargs)
    return AntigravitySignInDriver(
        store,
        n,
        attempt_id,
        browser,
        submit_code=handoff,
        authorization_url=AUTH_URL,
        **defaults,
    )


@pytest.mark.asyncio
async def test_happy_path_types_credentials_once_and_hands_the_pair_over(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    browser = FakeBrowser()
    handoff = RecordingHandoff()

    await _driver(store, n, attempt_id, browser, handoff).run()

    assert browser.typed == [EMAIL, PASSWORD]
    assert handoff.submitted == [(AUTH_CODE, STATE)]
    state = store.load_state(n)
    assert state["step"] == "await_token"
    # Neither the code nor the state ever reaches the attempt state.
    rendered = json.dumps(state)
    assert AUTH_CODE not in rendered and STATE not in rendered


@pytest.mark.asyncio
async def test_a_failing_or_empty_find_retries_until_the_grace_ends(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    handoff = RecordingHandoff()
    browser = FakeBrowser(pair=None)
    clock, sleep = _clocks(step_scale=4.0)

    with pytest.raises(AttemptParked):
        await _driver(store, n, attempt_id, browser, handoff, clock=clock, sleep=sleep).run()
    assert browser.find_calls > 1
    assert handoff.submitted == []
    # The repeated find misses park the attempt with the owner, not a crash.

    error_browser = FakeBrowser(error=True, pair=(AUTH_CODE, STATE))
    handoff2 = RecordingHandoff()
    clock2, sleep2 = _clocks(step_scale=4.0)
    with pytest.raises(AttemptParked):
        await _driver(store, n, attempt_id, error_browser, handoff2, clock=clock2, sleep=sleep2).run()
    assert handoff2.submitted == []


@pytest.mark.asyncio
async def test_run_without_a_published_url_fails_fast(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    store.heartbeat_attempt(n, attempt_id, step="browser")
    driver = AntigravitySignInDriver(
        store, n, attempt_id, FakeBrowser(), submit_code=RecordingHandoff(), authorization_url=""
    )
    with pytest.raises(AttemptFailed) as error:
        await driver.run()
    assert getattr(error.value, "code", "") == "flow_lost"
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

    browser = HostileBrowser()
    handoff = RecordingHandoff()
    with pytest.raises(AttemptFailed) as error:
        await _driver(store, n, attempt_id, browser, handoff).run()
    assert getattr(error.value, "code", "") == "focus_lost"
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

    browser = RejectingBrowser()
    handoff = RecordingHandoff()
    with pytest.raises(AttemptFailed) as error:
        await _driver(store, n, attempt_id, browser, handoff).run()
    assert getattr(error.value, "code", "") == "bad_password"
    assert error.value.permanent is True
    assert browser.typed == [EMAIL, PASSWORD]
    assert handoff.submitted == []


@pytest.mark.asyncio
async def test_a_second_pair_submission_is_refused_by_the_handoff(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    browser = FakeBrowser()
    handoff = RecordingHandoff()
    handoff(AUTH_CODE, STATE)

    driver = _driver(store, n, attempt_id, browser, handoff)
    # The adapter slot is bounded to one pair; the driver would retry forever.
    assert driver._submit_code(AUTH_CODE, STATE) is True  # recording accepts, slot check is the adapter's
    from app.modules.autologin.local.antigravity_worker import _CallbackHandoff

    slot = _CallbackHandoff()
    assert slot.submit(AUTH_CODE, STATE) is True
    assert slot.submit("4/0AbCdEfGhIjKlMnOpQrStUvWxYz-98765", "b" * 64) is False
    assert slot.take() == (AUTH_CODE, STATE)
    assert slot.take() is None


def test_the_callback_page_predicate_is_shared_with_the_classifier() -> None:
    assert is_callback_url(CALLBACK_URL) is True
