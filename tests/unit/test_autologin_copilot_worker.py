from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Any

import pytest
from cryptography.fernet import Fernet

from app.core.clients.copilot_oauth import COPILOT_OAUTH_ERROR_MESSAGES
from app.core.crypto import TokenEncryptor
from app.modules.account_providers.copilot_auth import CopilotDeviceFlowOutcome, CopilotDeviceFlowStart
from app.modules.autologin.local.copilot_worker import (
    COPILOT_PROVIDER_KEY,
    build_local_copilot_attempt_worker,
    copilot_account_key_for,
)
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore

pytestmark = pytest.mark.unit

PASSWORD = "test-password-not-a-real-credential"
SECRET = "JBSWY3DPEHPK3PXP"
EMAIL = "first@example.org"
USER_CODE = "ABCD-EFGH"
DEVICE_CODE = "copilot-device-code-secret"
FLOW_ID = "copilot-flow-1"

IDENTIFIER_INPUT = InputSnapshot(type="text", name="login", id="login_field")
PASSWORD_INPUT = InputSnapshot(type="password", name="password")
BLANK = PageSnapshot(url="about:blank")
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
    buttons=("Authorize github",),
)
DONE_PAGE = PageSnapshot(
    url="https://github.com/login/device/success",
    text="Congratulations, you're all set! Your device is now connected.",
    ready="complete",
)


class FakeBrowser:
    """Same scripted-snapshot fake the driver tests use, trimmed to this flow."""

    def __init__(self, store: LocalAutologinStore, n: int, pages) -> None:
        self._store = store
        self._n = n
        self._pages = list(pages)
        self.typed: list[str] = []
        self.buttons: list[list[str]] = []
        self.state_snapshots: list[dict[str, object]] = []

    async def snapshot(self) -> PageSnapshot:
        self.state_snapshots.append(dict(self._store.load_state(self._n)))
        if not self._pages:
            raise AssertionError("FakeBrowser ran out of scripted pages")
        return self._pages.pop(0)

    async def goto(self, url: str) -> None:
        return None

    async def wait_ready(self) -> bool:
        return True

    async def click_texts(self, texts: list[str]) -> bool:
        self.buttons.append(list(texts))
        return True

    async def focus(self, kind: str) -> bool:
        return True

    async def type_text(self, text: str) -> None:
        self.typed.append(text)

    async def submit(self) -> bool:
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

    async def find_auth_code(self) -> str | None:
        return None

    async def find_oauth_callback(self) -> tuple[str, str] | None:
        return None

    async def sms_channel(self) -> dict[str, bool]:
        return {"found": False, "checked": False}


class FakeCopilotService:
    """Deterministic stand-in for CopilotDeviceOnboardingService.start_flow/poll_flow."""

    def __init__(self, outcomes, *, on_poll=None, blocking: bool = False) -> None:
        self.outcomes = list(outcomes)
        self.on_poll = on_poll
        self.blocking = blocking
        self.started: list[str] = []
        self.polled: list[str] = []
        self.poll_started = asyncio.Event()
        self.poll_finished = False

    async def start_flow(self, *, account_key: str) -> CopilotDeviceFlowStart:
        self.started.append(account_key)
        return CopilotDeviceFlowStart(
            flow_id=FLOW_ID,
            user_code=USER_CODE,
            verification_url="https://github.com/login/device",
            interval_seconds=5,
            expires_in_seconds=600,
        )

    async def poll_flow(self, flow_id: str) -> CopilotDeviceFlowOutcome:
        self.polled.append(flow_id)
        self.poll_started.set()
        try:
            if self.blocking:
                await asyncio.Event().wait()
            if self.on_poll is not None:
                await self.on_poll()
            outcome = self.outcomes.pop(0) if self.outcomes else None
            if isinstance(outcome, BaseException):
                raise outcome
            if outcome is not None:
                return outcome
            return CopilotDeviceFlowOutcome(
                status="pending", flow_id=flow_id, interval_seconds=5, expires_in_seconds=600
            )
        finally:
            self.poll_finished = True


def _service_factory(fake: FakeCopilotService):
    @asynccontextmanager
    async def factory():
        yield fake

    return factory


def _pending() -> CopilotDeviceFlowOutcome:
    return CopilotDeviceFlowOutcome(status="pending", flow_id=FLOW_ID, interval_seconds=5, expires_in_seconds=600)


def _success(account_key: str) -> CopilotDeviceFlowOutcome:
    return CopilotDeviceFlowOutcome(status="success", flow_id=FLOW_ID, account_key=account_key, account_created=True)


def _store(tmp_path, *, with_totp: bool = True) -> tuple[LocalAutologinStore, int, str]:
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account(EMAIL, provider="github_copilot")
    fields: dict[str, str] = {"email": EMAIL, "password": PASSWORD}
    if with_totp:
        fields["totp_secret"] = SECRET
    store.save_credentials(n, **fields)
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


def _clocks():
    driver_now = 0.0
    oauth_now = 1000.0

    def driver_clock() -> float:
        return driver_now

    async def driver_sleep(seconds: float) -> None:
        # Yield to the loop so the concurrently spawned poll task runs too.
        await asyncio.sleep(0)
        nonlocal driver_now
        driver_now += seconds

    def oauth_clock() -> float:
        return oauth_now

    async def oauth_sleep(seconds: float) -> None:
        await asyncio.sleep(0)
        nonlocal oauth_now
        oauth_now += seconds

    return driver_clock, driver_sleep, oauth_clock, oauth_sleep


def _worker(store, n, attempt_id, browser, fake, *, with_totp=True):
    driver_clock, driver_sleep, oauth_clock, oauth_sleep = _clocks()
    return build_local_copilot_attempt_worker(
        store,
        n,
        attempt_id,
        browser,
        service_factory=_service_factory(fake),
        oauth_clock=oauth_clock,
        oauth_sleep=oauth_sleep,
        driver_clock=driver_clock,
        driver_sleep=driver_sleep,
    )


def _pages() -> list[PageSnapshot]:
    return [BLANK, DEVICE_PAGE, DEVICE_PAGE, CONSENT_PAGE, DONE_PAGE]


@pytest.mark.asyncio
async def test_complete_sign_in_persists_only_the_provider_link(tmp_path, caplog) -> None:
    store, n, attempt_id = _store(tmp_path)
    fake = FakeCopilotService([_pending(), _success(copilot_account_key_for(n))])
    browser = FakeBrowser(store, n, _pages())
    caplog.set_level(logging.DEBUG)

    await _worker(store, n, attempt_id, browser, fake).run()

    # One device flow under the record's stable key; one bounded poll per loop.
    assert fake.started == [copilot_account_key_for(n)]
    assert fake.polled == [FLOW_ID, FLOW_ID]
    marker = store.view_onboarding(n)
    assert marker is not None
    assert marker["state"] == "done"
    assert marker["provider"] == COPILOT_PROVIDER_KEY
    assert marker["provider_account_key"] == copilot_account_key_for(n)
    published = [
        snapshot
        for snapshot in browser.state_snapshots
        if snapshot.get("verification_url") == "https://github.com/login/device"
        and snapshot.get("user_code") == USER_CODE
    ]
    assert published
    state = store.load_state(n)
    assert state["state"] == "done"
    # Secret-free surfaces: browser typing carries the flow, state carries only safe facts.
    assert browser.typed == [USER_CODE]
    rendered = str(state) + json.dumps(marker) + caplog.text
    assert PASSWORD not in rendered and SECRET not in rendered and DEVICE_CODE not in rendered
    assert store.current_attempt() is None


@pytest.mark.asyncio
async def test_proof_failure_keeps_the_attempt_and_the_marker_untouched(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    fake = FakeCopilotService(
        [
            _pending(),
            CopilotDeviceFlowOutcome(
                status="error", flow_id=FLOW_ID, error_message=COPILOT_OAUTH_ERROR_MESSAGES["bad_credentials"]
            ),
        ]
    )
    browser = FakeBrowser(store, n, _pages())

    from app.modules.autologin.local.driver import AttemptFailed

    with pytest.raises(AttemptFailed) as exc_info:
        await _worker(store, n, attempt_id, browser, fake).run()

    assert exc_info.value.code == "copilot_error"
    assert COPILOT_OAUTH_ERROR_MESSAGES["bad_credentials"] in str(exc_info.value)
    # Nothing landed: no marker done, attempt still owned for the supervisor to settle.
    pending_marker = store.view_onboarding(n)
    assert pending_marker is not None and pending_marker["state"] == "pending"
    assert store.current_attempt() == {"n": n, "attempt_id": attempt_id}
    assert store.finish_attempt(n, attempt_id, status="failed", step="copilot_error")


@pytest.mark.asyncio
async def test_terminal_flow_outcomes_map_to_safe_driver_failures(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    from app.modules.autologin.local.driver import AttemptFailed

    assert store.finish_attempt(n, attempt_id, status="failed", step="cancelled")
    for status, code in (("expired", "device_expired"), ("denied", "authorization_denied")):
        fresh_attempt = store.claim_attempt(n, manual=True)["attempt_id"]
        fake = FakeCopilotService([CopilotDeviceFlowOutcome(status=status, flow_id=FLOW_ID)])
        with pytest.raises(AttemptFailed) as exc_info:
            await _worker(store, n, fresh_attempt, FakeBrowser(store, n, _pages()), fake).run()
        assert exc_info.value.code == code
        assert store.finish_attempt(n, fresh_attempt, status="failed", step=code)


@pytest.mark.asyncio
async def test_stale_success_never_reaches_the_onboarding_marker(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    replacement: list[str] = []

    async def replace_attempt() -> None:
        assert store.finish_attempt(n, attempt_id, status="failed", step="cancelled")
        replacement.append(store.claim_attempt(n, manual=True)["attempt_id"])

    fake = FakeCopilotService([_pending(), _success(copilot_account_key_for(n))], on_poll=replace_attempt)
    with pytest.raises(LocalAutologinConflictError):
        await _worker(store, n, attempt_id, FakeBrowser(store, n, _pages()), fake).run()

    assert replacement
    stale_marker = store.view_onboarding(n)
    assert stale_marker is not None and stale_marker["state"] == "pending"
    assert store.current_attempt() == {"n": n, "attempt_id": replacement[0]}
    store.finish_attempt(n, replacement[0], status="failed")


@pytest.mark.asyncio
async def test_worker_cancellation_cancels_the_pending_poll(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    fake = FakeCopilotService([], blocking=True)
    task = asyncio.create_task(_worker(store, n, attempt_id, FakeBrowser(store, n, _pages()), fake).run())

    await asyncio.wait_for(fake.poll_started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert fake.poll_finished is True
    cancelled_marker = store.view_onboarding(n)
    assert cancelled_marker is not None and cancelled_marker["state"] == "pending"
    assert store.current_attempt() == {"n": n, "attempt_id": attempt_id}
    store.finish_attempt(n, attempt_id, status="failed", step="cancelled")


@pytest.mark.asyncio
async def test_driver_failure_cancels_and_awaits_the_poll(tmp_path) -> None:
    store, n, attempt_id = _store(tmp_path)
    fake = FakeCopilotService([], blocking=True)

    class FailingBrowser(FakeBrowser):
        async def snapshot(self) -> PageSnapshot:
            raise RuntimeError("driver failed")

    from app.modules.autologin.local.copilot_worker import LocalCopilotDeviceOAuthFlow
    from app.modules.autologin.local.github_driver import GitHubSignInDriver
    from app.modules.autologin.local.worker import AttemptWorker

    driver_clock, driver_sleep, oauth_clock, oauth_sleep = _clocks()
    oauth = LocalCopilotDeviceOAuthFlow(store, _service_factory(fake), clock=oauth_clock, sleep=oauth_sleep)
    from app.modules.autologin.local.driver import AttemptFailed

    async def unused_onboard(raw: bytes) -> dict[str, Any]:
        return {}

    with pytest.raises(AttemptFailed, match="Окно браузера не отвечает"):
        await AttemptWorker(
            store,
            n,
            attempt_id,
            oauth,
            lambda user_code: GitHubSignInDriver(
                store,
                n,
                attempt_id,
                FailingBrowser(store, n, [BLANK]),
                user_code,
                clock=driver_clock,
                sleep=driver_sleep,
            ),
            unused_onboard,
        ).run()

    assert fake.poll_finished is True
