"""Worker-adapter tests for the Cursor local autologin path."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.account_providers.cursor_auth import (
    CursorSignInFlowCapacityError,
    CursorSignInFlowOutcome,
    CursorSignInFlowStart,
    CursorSignInFlowUnknownError,
)
from app.modules.autologin.local.cursor_worker import (
    LocalCursorLogin,
    LocalCursorSignInFlow,
    build_local_cursor_attempt_worker,
    onboard_local_cursor,
)
from app.modules.autologin.local.driver import AttemptFailed
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore
from app.modules.autologin.local.worker import AttemptWorker

pytestmark = pytest.mark.unit

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
LOGIN_URL = "https://cursor.com/loginDeepControl?challenge=abc&uuid=def"
SUBJECT = "cursor-subject-1"


class FakeCursorService:
    """Deterministic stand-in for the two CursorSignInOnboardingService entry points."""

    def __init__(self) -> None:
        self.start_results: list[CursorSignInFlowStart | Exception] = []
        self.poll_results: list[CursorSignInFlowOutcome | Exception] = []
        self.start_calls = 0
        self.poll_calls = 0

    async def start_flow(self) -> CursorSignInFlowStart:
        self.start_calls += 1
        item = self.start_results.pop(0) if self.start_results else _start()
        if isinstance(item, Exception):
            raise item
        return item

    async def poll_flow(self, flow_id: str) -> CursorSignInFlowOutcome:
        self.poll_calls += 1
        item = self.poll_results.pop(0) if self.poll_results else _outcome({"status": "pending"})
        if isinstance(item, Exception):
            raise item
        return item


def _start() -> CursorSignInFlowStart:
    return CursorSignInFlowStart(flow_id="flow-1", login_url=LOGIN_URL, expires_in_seconds=600)


def _outcome(item: dict) -> CursorSignInFlowOutcome:
    return CursorSignInFlowOutcome(flow_id="flow-1", **item)


class FakeBrowser:
    async def snapshot(self):
        from app.modules.autologin.local.screens import PageSnapshot

        return PageSnapshot(
            url="https://cursor.com/loginDeepControl/done",
            text="Successfully logged in. You can close this window.",
            ready="complete",
        )

    async def goto(self, url: str) -> None:
        return None

    async def wait_ready(self) -> bool:
        return True

    async def click_texts(self, texts: list[str]) -> bool:
        return True

    async def focus(self, kind: str) -> bool:
        return True

    async def type_text(self, text: str) -> None:
        return None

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

    async def phone_country(self, info) -> dict | None:
        return None

    async def find_auth_code(self) -> str | None:
        return None

    async def find_oauth_callback(self) -> tuple[str, str] | None:
        return None

    async def sms_channel(self) -> dict:
        return {"found": False, "checked": False}


def _clocks():
    now = 1000.0

    def clock() -> float:
        return now

    async def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    return clock, sleep


def _record(tmp_path) -> tuple[LocalAutologinStore, int, str]:
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account(EMAIL, provider="cursor")
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


def _worker(store, n, attempt_id, service: FakeCursorService, browser=None) -> AttemptWorker:
    oauth_clock, oauth_sleep = _clocks()
    driver_clock, driver_sleep = _clocks()

    @asynccontextmanager
    async def factory():
        yield service

    return build_local_cursor_attempt_worker(
        store,
        n,
        attempt_id,
        browser if browser is not None else FakeBrowser(),
        service_factory=factory,
        oauth_clock=oauth_clock,
        oauth_sleep=oauth_sleep,
        driver_clock=driver_clock,
        driver_sleep=driver_sleep,
    )


@pytest.mark.asyncio
async def test_success_publishes_login_url_and_lands_the_provider_link(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    service = FakeCursorService()
    service.poll_results = [
        _outcome({"status": "pending", "interval_seconds": 2}),
        _outcome({"status": "success", "account_key": SUBJECT, "account_created": True}),
    ]

    await _worker(store, n, attempt_id, service).run()

    state = store.load_state(n)
    assert state["state"] == "done"
    marker = store.view_onboarding(n)
    assert marker is not None
    assert marker["state"] == "done"
    assert marker["provider"] == "cursor"
    assert marker["provider_account_key"] == SUBJECT
    assert store.current_attempt() is None
    # The record's email stays in step with the sign-in credentials.
    account = store.get_account(n)
    assert account is not None
    assert account["email"] == EMAIL


@pytest.mark.asyncio
async def test_start_publishes_the_login_url_without_a_user_code(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    service = FakeCursorService()
    oauth_clock, oauth_sleep = _clocks()

    @asynccontextmanager
    async def factory():
        yield service

    adapter = LocalCursorSignInFlow(store, factory, clock=oauth_clock, sleep=oauth_sleep)
    device = await adapter.start(n, attempt_id)

    assert isinstance(device, LocalCursorLogin)
    assert device.flow_id == "flow-1"
    assert device.login_url == LOGIN_URL
    assert device.user_code == ""
    state = store.load_state(n)
    assert state["step"] == "login_url"
    assert state["verification_url"] == LOGIN_URL
    assert state["expires_at"] == oauth_clock() + 600


@pytest.mark.asyncio
async def test_no_late_success_never_reaches_the_onboarding_link(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    service = FakeCursorService()
    service.poll_results = [_outcome({"status": "success", "account_key": SUBJECT, "account_created": True})]

    async def replace_attempt() -> None:
        assert store.finish_attempt(n, attempt_id, status="failed", step="cancelled")
        store.claim_attempt(n, manual=True)

    service_poll = service.poll_flow

    async def racing_poll(flow_id: str) -> CursorSignInFlowOutcome:
        outcome = await service_poll(flow_id)
        await replace_attempt()
        return outcome

    service.poll_flow = racing_poll  # type: ignore[method-assign]

    with pytest.raises(LocalAutologinConflictError):
        await _worker(store, n, attempt_id, service).run()

    marker = store.view_onboarding(n)
    assert marker is not None and marker["state"] == "pending"
    assert service.poll_calls == 1


@pytest.mark.asyncio
async def test_terminal_outcomes_map_to_failure_codes(tmp_path) -> None:
    for status, code in (("expired", "login_expired"), ("rejected", "login_rejected"), ("error", "cursor_error")):
        store, n, attempt_id = _record(tmp_path)
        service = FakeCursorService()
        service.poll_results = [_outcome({"status": status})]
        with pytest.raises(AttemptFailed) as exc_info:
            await _worker(store, n, attempt_id, service).run()
        assert exc_info.value.code == code
        assert exc_info.value.permanent is False
        pending = store.view_onboarding(n)
        assert pending is not None and pending["state"] == "pending"
        store.finish_attempt(n, attempt_id, status="failed", step=code)


@pytest.mark.asyncio
async def test_capacity_and_lost_flow_fail_without_secrets(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    service = FakeCursorService()
    service.start_results = [CursorSignInFlowCapacityError()]
    with pytest.raises(AttemptFailed) as capacity_error:
        await _worker(store, n, attempt_id, service).run()
    assert capacity_error.value.code == "flow_capacity"

    store.finish_attempt(n, attempt_id, status="failed", step="flow_capacity")
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    service = FakeCursorService()
    service.poll_results = [CursorSignInFlowUnknownError()]
    with pytest.raises(AttemptFailed) as lost_error:
        await _worker(store, n, attempt_id, service).run()
    assert lost_error.value.code == "flow_lost"
    lost_marker = store.view_onboarding(n)
    assert lost_marker is not None and lost_marker["state"] == "pending"


@pytest.mark.asyncio
async def test_rerun_of_the_same_identity_updates_the_single_row(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    raw = json.dumps({"provider": "cursor", "account_key": SUBJECT, "account_created": True}).encode()
    first = await onboard_local_cursor(store, n, raw)
    assert first == {"provider": "cursor", "account_key": SUBJECT}

    second = await onboard_local_cursor(store, n, json.dumps({"provider": "cursor", "account_key": SUBJECT}).encode())
    assert second == first
    marker = store.view_onboarding(n)
    assert marker is not None
    assert marker["provider_account_key"] == SUBJECT


async def test_onboarding_link_rejects_foreign_or_invalid_summaries(tmp_path) -> None:
    from cryptography.fernet import Fernet as _F

    store = LocalAutologinStore(tmp_path / "autologin2", TokenEncryptor(key=_F.generate_key()))
    n = store.create_account(EMAIL, provider="cursor")
    for bad_raw in (
        b"",
        b"x" * (17 * 1024),
        json.dumps({"provider": "grok", "account_key": SUBJECT}).encode(),
        json.dumps({"provider": "cursor", "account_key": "  "}).encode(),
        b"not json",
    ):
        with pytest.raises((ValueError, LookupError)):
            await onboard_local_cursor(store, n, bad_raw)
