from __future__ import annotations

from dataclasses import replace

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local import screens
from app.modules.autologin.local.driver import AttemptFailed, AttemptParked, LocalSignInDriver
from app.modules.autologin.local.screens import FrameSnapshot, InputSnapshot, PageSnapshot, SwitchSnapshot
from app.modules.autologin.local.store import LocalAutologinStore
from app.modules.autologin.local.totp import totp

pytestmark = pytest.mark.unit

LOGIN = PageSnapshot(url=screens.LOGIN_URL)
EMAIL = replace(LOGIN, inputs=(InputSnapshot(type="email"),))
PASSWORD = replace(LOGIN, inputs=(InputSnapshot(type="password"),))
TOTP = replace(LOGIN, text="Enter the code from your authenticator app", inputs=(InputSnapshot(ac="one-time-code"),))
DEVICE = PageSnapshot(
    url=screens.DEVICE_URL,
    inputs=tuple(InputSnapshot(name=f"character_{n}") for n in range(1, 10)),
)
CONSENT = PageSnapshot(url=screens.DEVICE_URL, text="Continue to Codex", buttons=("Continue",))
DONE = PageSnapshot(url=f"{screens.DEVICE_URL}/success", text="You can close this window")
SWITCH = SwitchSnapshot("Enable device code sign-in for Codex")
SETTINGS = PageSnapshot(url=screens.SETTINGS_URL, has_prompt=True, switches=(SWITCH,))
SETTINGS_ON = replace(SETTINGS, switches=(replace(SWITCH, checked=True),))
CF = replace(
    LOGIN,
    text="Verify you are human. Cloudflare",
    frames=(FrameSnapshot("https://challenges.cloudflare.com/cdn-cgi/challenge-platform/turnstile"),),
)


class FakeBrowser:
    def __init__(self, pages) -> None:
        self.pages = iter(pages)
        self.typed = []
        self.clicks = []
        self.captcha_clicks = []
        self.buttons = []
        self.keys = []
        self.goto_urls = []
        self.switches = []

    async def snapshot(self):
        return next(self.pages)

    async def goto(self, url):
        self.goto_urls.append(url)

    async def wait_ready(self):
        return True

    async def click_texts(self, texts):
        self.buttons.append(list(texts))
        return True

    async def focus(self, kind):
        return True

    async def type_text(self, text):
        self.typed.append(text)

    async def submit(self):
        return True

    async def key(self, key):
        self.keys.append(key)

    async def scroll(self, dy):
        pass

    async def click_switch(self, match):
        self.switches.append(match)
        return True

    async def click(self, x, y):
        self.clicks.append((x, y))

    async def captcha_click(self, x, y):
        self.captcha_clicks.append((x, y))
        return True


def _store(tmp_path):
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account("first@example.org")
    store.save_credentials(
        n,
        email="first@example.org",
        password="test-password-not-a-real-credential",
        totp_secret="JBSWY3DPEHPK3PXP",
    )
    return store, n, store.claim_attempt(n, manual=True)["attempt_id"]


@pytest.mark.asyncio
async def test_driver_executes_full_flow_and_stops_for_owned_oauth(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    browser = FakeBrowser(
        [EMAIL, PASSWORD, TOTP, DEVICE, DEVICE, SETTINGS, SETTINGS, SETTINGS_ON, DEVICE, CONSENT, DONE]
    )
    now = 0.0

    async def sleep(seconds):
        nonlocal now
        now += seconds

    driver = LocalSignInDriver(
        store,
        n,
        attempt_id,
        browser,
        "ABCD-EFGH",
        clock=lambda: now,
        wall_clock=lambda: 1000,
        sleep=sleep,
    )
    await driver.run()

    assert browser.typed == [
        "first@example.org",
        "test-password-not-a-real-credential",
        totp("JBSWY3DPEHPK3PXP", 1000),
        "ABCDEFGH",
    ]
    assert browser.goto_urls == [screens.SETTINGS_URL, screens.DEVICE_URL]
    assert browser.switches == ["device code"]
    assert browser.buttons[-2:] == [["Continue", "Продолжить", "Submit", "Подтвердить"], list(screens.CONSENT_BUTTONS)]
    assert store.load_state(n)["step"] == "await_token"
    assert store.current_attempt() == {"n": n, "attempt_id": attempt_id}
    assert store.finish_attempt(n, attempt_id, status="done")


@pytest.mark.asyncio
async def test_driver_wrong_password_is_permanent_failure(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    wrong = replace(PASSWORD, text="Incorrect email address or password")
    browser = FakeBrowser([PASSWORD, wrong])
    now = 0.0

    async def sleep(seconds):
        nonlocal now
        now += seconds

    with pytest.raises(AttemptFailed) as error:
        await LocalSignInDriver(store, n, attempt_id, browser, "CODE", clock=lambda: now, sleep=sleep).run()

    assert error.value.code == "bad_password"
    assert error.value.permanent is True
    assert len(browser.typed) == 1
    assert store.finish_attempt(n, attempt_id, status="failed", halt=True)


@pytest.mark.asyncio
async def test_cloudflare_uses_agent_coordinates_and_finishes_after_clearing(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    browser = FakeBrowser([CF] * 21 + [DONE])
    now = 0.0

    async def sleep(seconds):
        nonlocal now
        now += seconds

    await LocalSignInDriver(store, n, attempt_id, browser, "CODE", clock=lambda: now, sleep=sleep).run()

    assert browser.captcha_clicks == [(213, 336)]
    assert browser.clicks == []
    assert store.load_state(n)["step"] == "await_token"
    assert store.finish_attempt(n, attempt_id, status="done")


@pytest.mark.asyncio
async def test_owner_wait_parks_without_closing_browser_or_spending_work_budget(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    unknown = replace(LOGIN, text="Unrecognized page")
    browser = FakeBrowser(())

    async def snapshot():
        return unknown

    browser.snapshot = snapshot
    now = 0.0

    async def sleep(seconds):
        nonlocal now
        now += seconds

    with pytest.raises(AttemptParked):
        await LocalSignInDriver(store, n, attempt_id, browser, "CODE", clock=lambda: now, sleep=sleep).run()

    state = store.load_state(n)
    assert state["state"] == "waiting_owner"
    assert state["step"] == "unknown_screen"
    assert store.current_attempt() == {"n": n, "attempt_id": attempt_id}
    assert store.finish_attempt(n, attempt_id, status="parked")
