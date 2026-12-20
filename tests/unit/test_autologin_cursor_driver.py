"""Fake-browser driver tests for the Cursor automatic sign-in."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.cursor_driver import CursorSignInDriver
from app.modules.autologin.local.driver import AttemptFailed, AttemptParked
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore

pytestmark = pytest.mark.unit

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
OWNER_CODE = "123456"
LOGIN_URL = "https://cursor.com/loginDeepControl?challenge=abc&uuid=def"


def _credentials_page(*, email_filled: bool = False, password_filled: bool = False, error: str = "") -> PageSnapshot:
    text = "Sign in to Cursor" + (f" {error}" if error else "")
    return PageSnapshot(
        url="https://cursor.com/signin",
        text=text,
        ready="complete",
        inputs=(
            InputSnapshot(type="email", name="email", filled=email_filled),
            InputSnapshot(type="password", name="password", filled=password_filled),
        ),
    )


VERIFICATION_PAGE = PageSnapshot(
    url="https://cursor.com/verify",
    text="We sent a code to your email. Enter the verification code.",
    ready="complete",
    inputs=(InputSnapshot(ac="one-time-code", name="code"),),
)
DONE_PAGE = PageSnapshot(
    url="https://cursor.com/loginDeepControl/done",
    text="Successfully logged in. You can close this window.",
    ready="complete",
)
FOREIGN_PAGE = PageSnapshot(
    url="https://evil.com/steal",
    text="Search results",
    ready="complete",
    inputs=(InputSnapshot(type="email", name="email"),),
)


class StatefulBrowser:
    """A page that changes only when the automation acts on it.

    Typing fills the corresponding field; a submit or a continue-like click
    moves the page to the success screen, mirroring the real sign-in page's
    transitions without encoding any proven Cursor DOM.
    """

    def __init__(self, start: PageSnapshot) -> None:
        self.page = start
        self.typed: list[str] = []
        self.focused: list[str] = []
        self.submits = 0
        self.clicks: list[list[str]] = []

    async def snapshot(self) -> PageSnapshot:
        return self.page

    async def goto(self, url: str) -> None:
        return None

    async def wait_ready(self) -> bool:
        return True

    async def click_texts(self, texts: list[str]) -> bool:
        self.clicks.append(list(texts))
        if any("continue" in text for text in texts):
            self.page = DONE_PAGE
            return True
        return True

    async def focus(self, kind: str) -> bool:
        self.focused.append(kind)
        return True

    async def type_text(self, text: str) -> None:
        self.typed.append(text)
        if text == EMAIL:
            self.page = _credentials_page(email_filled=True)
        elif text == PASSWORD:
            self.page = _credentials_page(email_filled=True, password_filled=True)
        elif text == OWNER_CODE:
            self.page = DONE_PAGE

    async def submit(self) -> bool:
        self.submits += 1
        if "signin" in self.page.url:
            self.page = DONE_PAGE
        return True

    async def click_switch(self, match: str) -> bool:
        return True

    async def key(self, key: str) -> None:
        return None

    async def scroll(self, dy: int) -> None:
        return None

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


class FocusStealingBrowser(StatefulBrowser):
    """Focus succeeds but the page then shows a foreign URL."""

    async def snapshot(self) -> PageSnapshot:
        if self.focused:
            return FOREIGN_PAGE
        return self.page


class FakeClock:
    """Monotonic clock advanced by the driver's own sleeps."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def time(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def _record(tmp_path, *, provider: str = "cursor") -> tuple[LocalAutologinStore, int, str]:
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account(EMAIL, provider=provider)
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    store.save_state(n, verification_url=LOGIN_URL)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


def _driver(store, n, attempt_id, browser) -> CursorSignInDriver:
    clock = FakeClock()
    return CursorSignInDriver(store, n, attempt_id, browser, clock=clock.time, wall_clock=clock.time, sleep=clock.sleep)


@pytest.mark.asyncio
async def test_happy_path_types_credentials_once_and_stops_at_success(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    browser = StatefulBrowser(_credentials_page())
    await _driver(store, n, attempt_id, browser).run()

    assert browser.typed == [EMAIL, PASSWORD]
    state = store.load_state(n)
    # No secret value ever lands in the attempt state.
    assert EMAIL not in str(state)
    assert PASSWORD not in str(state)
    assert state["step"] == "await_token"


@pytest.mark.asyncio
async def test_focus_on_a_foreign_page_fails_before_typing(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    browser = FocusStealingBrowser(_credentials_page())
    with pytest.raises(AttemptFailed) as exc_info:
        await _driver(store, n, attempt_id, browser).run()
    assert exc_info.value.code == "focus_lost"
    assert browser.typed == []


@pytest.mark.asyncio
async def test_wrong_password_fails_terminally_with_one_typing(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    browser = StatefulBrowser(_credentials_page())
    typed_wrong_password = False
    rejected = False

    async def type_text(text: str) -> None:
        nonlocal typed_wrong_password, rejected
        await StatefulBrowser.type_text(browser, text)
        if text == PASSWORD:
            typed_wrong_password = True
            rejected = True
            # The upstream rejects the password: same page, error text.
            browser.page = _credentials_page(email_filled=True, password_filled=True, error="Incorrect password")

    async def submit() -> bool:
        browser.submits += 1
        if not rejected:
            browser.page = DONE_PAGE
        return True

    browser.type_text = type_text  # type: ignore[method-assign]
    browser.submit = submit  # type: ignore[method-assign]
    with pytest.raises(AttemptFailed) as exc_info:
        await _driver(store, n, attempt_id, browser).run()
    assert exc_info.value.code == "bad_password"
    assert exc_info.value.permanent is True
    assert typed_wrong_password
    assert browser.typed == [EMAIL, PASSWORD]


@pytest.mark.asyncio
async def test_verification_code_comes_from_the_owner_inbox(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    store.put_inbox(n, "sms_code", OWNER_CODE)
    browser = StatefulBrowser(VERIFICATION_PAGE)
    await _driver(store, n, attempt_id, browser).run()
    assert browser.typed == [OWNER_CODE]
    assert store.take_inbox(n, "sms_code") is None
    state = store.load_state(n)
    assert OWNER_CODE not in str(state)
    assert state["step"] == "await_token"


@pytest.mark.asyncio
async def test_owner_wait_reports_the_code_request_then_parks(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    # No inbox code ever arrives: the driver holds the attempt open for the
    # owner and finally parks instead of typing anything.
    browser = StatefulBrowser(VERIFICATION_PAGE)
    with pytest.raises(AttemptParked):
        await _driver(store, n, attempt_id, browser).run()
    assert browser.typed == []
    state = store.load_state(n)
    assert state["state"] in ("need_sms_code", "waiting_owner")
    assert "verification code" in (state.get("error") or "") or state.get("error") is None


@pytest.mark.asyncio
async def test_lost_login_url_fails_fast_and_navigates_nowhere(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    store.save_state(n, verification_url=None)
    browser = StatefulBrowser(DONE_PAGE)
    with pytest.raises(AttemptFailed) as exc_info:
        await _driver(store, n, attempt_id, browser).run()
    assert exc_info.value.code == "flow_lost"
    assert browser.clicks == []


@pytest.mark.asyncio
async def test_lost_ownership_stops_the_driver(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    browser = StatefulBrowser(_credentials_page())

    class StealingStore:
        """Yields ownership away after the first heartbeat."""

        def __init__(self, inner: LocalAutologinStore) -> None:
            self._inner = inner
            self.calls = 0

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

        def heartbeat_attempt(self, *args, **kwargs):
            self.calls += 1
            if self.calls > 1:
                return False
            return self._inner.heartbeat_attempt(*args, **kwargs)

    with pytest.raises(LocalAutologinConflictError):
        await _driver(StealingStore(store), n, attempt_id, browser).run()
    assert browser.typed == []
