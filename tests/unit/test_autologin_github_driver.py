from __future__ import annotations

from dataclasses import replace

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local import github_screens
from app.modules.autologin.local.driver import AttemptFailed, AttemptParked
from app.modules.autologin.local.github_driver import GitHubSignInDriver
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore
from app.modules.autologin.local.totp import totp

pytestmark = pytest.mark.unit

PASSWORD = "test-password-not-a-real-credential"
SECRET = "JBSWY3DPEHPK3PXP"
EMAIL = "first@example.org"
USER_CODE = "ABCD-EFGH"

IDENTIFIER_INPUT = InputSnapshot(type="text", name="login", id="login_field")
PASSWORD_INPUT = InputSnapshot(type="password", name="password")
OTP_INPUT = InputSnapshot(name="otp", ac="one-time-code")
BLANK = PageSnapshot(url="about:blank")
CREDENTIALS_EMPTY = PageSnapshot(
    url="https://github.com/login",
    text="Sign in to GitHub",
    ready="complete",
    inputs=(IDENTIFIER_INPUT, PASSWORD_INPUT),
)
CREDENTIALS_EMAIL_FILLED = replace(
    CREDENTIALS_EMPTY,
    inputs=(replace(IDENTIFIER_INPUT, filled=True), PASSWORD_INPUT),
)
CREDENTIALS_BAD_PASSWORD = replace(
    CREDENTIALS_EMPTY,
    text="Incorrect username or password. Sign in to GitHub",
    inputs=(replace(IDENTIFIER_INPUT, filled=True), replace(PASSWORD_INPUT, filled=True)),
)
TOTP_PAGE = PageSnapshot(
    url="https://github.com/two-factor",
    text="Two-factor authentication. Enter the code from your two-factor app.",
    ready="complete",
    inputs=(OTP_INPUT,),
)
DEVICE_PAGE = PageSnapshot(
    url="https://github.com/login/device",
    text="Enter your device code",
    ready="complete",
    inputs=(InputSnapshot(name="user_code"),),
)
CONSENT_PAGE = PageSnapshot(
    url="https://github.com/login/oauth/authorize",
    text="GitHub Copilot Chat by github wants to access your account",
    ready="complete",
    buttons=("Authorize github", "Cancel"),
)
DONE_PAGE = PageSnapshot(
    url="https://github.com/login/device/success",
    text="Congratulations, you're all set! Your device is now connected.",
    ready="complete",
)
UNKNOWN_PAGE = PageSnapshot(url="https://github.com/somewhere", text="Something else entirely", ready="complete")


class FakeBrowser:
    def __init__(
        self,
        store: LocalAutologinStore,
        n: int,
        pages,
        *,
        loop_last: bool = False,
    ) -> None:
        self._store = store
        self._n = n
        self._pages = list(pages)
        self._loop_last = loop_last
        self.typed: list[str] = []
        self.focus_kinds: list[str] = []
        self.goto_urls: list[str] = []
        self.buttons: list[list[str]] = []
        self.keys: list[str] = []
        self.switches: list[str] = []
        self.submit_calls = 0
        self.state_snapshots: list[dict[str, object]] = []

    async def snapshot(self) -> PageSnapshot:
        state = self._store.load_state(self._n)
        self.state_snapshots.append(dict(state))
        if self._pages:
            return self._pages.pop(0)
        if self._loop_last:
            return self._pages_last
        raise AssertionError("FakeBrowser ran out of scripted pages")

    def push_last(self, page: PageSnapshot) -> None:
        self._pages_last = page

    async def goto(self, url: str) -> None:
        self.goto_urls.append(url)

    async def wait_ready(self) -> bool:
        return True

    async def click_texts(self, texts: list[str]) -> bool:
        self.buttons.append(list(texts))
        return True

    async def focus(self, kind: str) -> bool:
        self.focus_kinds.append(kind)
        return True

    async def type_text(self, text: str) -> None:
        self.typed.append(text)

    async def submit(self) -> bool:
        self.submit_calls += 1
        return True

    async def click_switch(self, match: str) -> bool:
        self.switches.append(match)
        return True

    async def key(self, key: str) -> None:
        self.keys.append(key)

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

    async def find_auth_code(self) -> str | None:
        return None

    async def find_oauth_callback(self) -> tuple[str, str] | None:
        return None

    async def sms_channel(self) -> dict[str, bool]:
        return {"found": False, "checked": False}


def _store(tmp_path, *, provider: str = "openai", with_totp: bool = True) -> tuple[LocalAutologinStore, int, str]:
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account(EMAIL, provider=provider)
    fields: dict[str, str] = {"email": EMAIL, "password": PASSWORD}
    if with_totp:
        fields["totp_secret"] = SECRET
    store.save_credentials(n, **fields)
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


def _clock():
    now = 0.0

    def clock() -> float:
        return now

    async def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    return clock, sleep


async def test_driver_signs_in_enters_the_device_code_and_stops_for_the_owned_flow(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    clock, sleep = _clock()
    browser = FakeBrowser(
        store,
        n,
        [
            BLANK,
            CREDENTIALS_EMPTY,
            CREDENTIALS_EMAIL_FILLED,
            replace(
                CREDENTIALS_EMAIL_FILLED,
                inputs=(replace(IDENTIFIER_INPUT, filled=True), replace(PASSWORD_INPUT, filled=True)),
            ),
            TOTP_PAGE,
            TOTP_PAGE,
            DEVICE_PAGE,
            DEVICE_PAGE,
            CONSENT_PAGE,
            DONE_PAGE,
        ],
    )
    driver = GitHubSignInDriver(
        store, n, attempt_id, browser, USER_CODE, clock=clock, wall_clock=lambda: 1000.0, sleep=sleep
    )

    await driver.run()

    assert browser.typed == [EMAIL, PASSWORD, totp(SECRET, 1000.0), USER_CODE]
    assert browser.focus_kinds == ["email", "password", "code", "code"]
    assert browser.goto_urls == [github_screens.GITHUB_DEVICE_URL]
    assert browser.buttons == [["authorize"]]
    assert browser.submit_calls == 3
    state = store.load_state(n)
    assert state["step"] == "await_token"
    assert store.current_attempt() == {"n": n, "attempt_id": attempt_id}
    state_json = str(state)
    assert PASSWORD not in state_json and SECRET not in state_json


@pytest.mark.parametrize("password_filled", [True, False])
async def test_wrong_password_is_terminal_without_repeated_lockout_attempts(tmp_path, password_filled: bool) -> None:
    store, n, attempt_id = _store(tmp_path)
    clock, sleep = _clock()
    error_page = replace(
        CREDENTIALS_BAD_PASSWORD,
        inputs=(replace(IDENTIFIER_INPUT, filled=True), replace(PASSWORD_INPUT, filled=password_filled)),
    )
    browser = FakeBrowser(store, n, [BLANK, CREDENTIALS_EMPTY, CREDENTIALS_EMAIL_FILLED, error_page])
    driver = GitHubSignInDriver(
        store, n, attempt_id, browser, USER_CODE, clock=clock, wall_clock=lambda: 1000.0, sleep=sleep
    )

    with pytest.raises(AttemptFailed) as exc_info:
        await driver.run()

    assert exc_info.value.code == "bad_password"
    assert exc_info.value.permanent is True
    assert browser.typed.count(PASSWORD) == 1
    # The supervisor path then halts the record so auto retries are refused.
    store.finish_attempt(n, attempt_id, status="failed", step=exc_info.value.code, halt=exc_info.value.permanent)
    with pytest.raises(LocalAutologinConflictError):
        store.claim_attempt(n, manual=False)


async def test_totp_waits_for_a_fresh_window_before_typing(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    browser = FakeBrowser(store, n, [])
    driver = GitHubSignInDriver(store, n, attempt_id, browser, USER_CODE, wall_clock=lambda: 29.0, sleep=sleep)

    code = await driver._secret_value("totp", fresh_window=True)

    assert code == totp(SECRET, 29.0)
    assert sleeps == [2.0]  # 1 s left in the window + 1


async def test_totp_without_a_secret_comes_from_the_owner_inbox(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path, provider="github_copilot", with_totp=False)
    store.put_inbox(n, "sms_code", "123456")
    clock, sleep = _clock()
    browser = FakeBrowser(store, n, [BLANK, TOTP_PAGE, TOTP_PAGE, TOTP_PAGE, TOTP_PAGE, CONSENT_PAGE, DONE_PAGE])
    driver = GitHubSignInDriver(
        store, n, attempt_id, browser, USER_CODE, clock=clock, wall_clock=lambda: 1000.0, sleep=sleep
    )

    await driver.run()

    assert "123456" in browser.typed
    assert store.take_inbox(n, "sms_code") is None
    assert any(snapshot.get("state") == "need_sms_code" for snapshot in browser.state_snapshots)
    assert store.load_state(n)["step"] == "await_token"
    assert PASSWORD not in str(store.load_state(n))


async def test_unknown_screen_parks_in_safe_need_help_without_credential_echo(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    clock, sleep = _clock()
    browser = FakeBrowser(store, n, [BLANK, UNKNOWN_PAGE], loop_last=True)
    browser.push_last(UNKNOWN_PAGE)
    driver = GitHubSignInDriver(
        store, n, attempt_id, browser, USER_CODE, clock=clock, wall_clock=lambda: 1000.0, sleep=sleep
    )

    with pytest.raises(AttemptParked):
        await driver.run()

    need_help = [snapshot for snapshot in browser.state_snapshots if snapshot.get("state") == "need_help"]
    assert need_help and need_help[0]["step"] == "unknown_screen"
    assert need_help[0]["error"] == github_screens.HELP_RU["unknown_screen"]
    rendered = str(browser.state_snapshots)
    assert PASSWORD not in rendered and SECRET not in rendered
    store.finish_attempt(n, attempt_id, status="parked", step="owner_wait")


async def test_driver_reports_a_dead_browser_as_a_terminal_page_error(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    clock, sleep = _clock()
    browser = FakeBrowser(store, n, [], loop_last=True)
    browser.push_last(DEVICE_PAGE)

    class DeadBrowser(FakeBrowser):
        async def snapshot(self):
            raise RuntimeError("agent gone")

    driver = GitHubSignInDriver(
        store, n, attempt_id, DeadBrowser(store, n, []), USER_CODE, clock=clock, wall_clock=lambda: 1000.0, sleep=sleep
    )

    with pytest.raises(AttemptFailed) as exc_info:
        await driver.run()

    assert exc_info.value.code == "browser_dead"
