"""Worker-adapter tests for the Antigravity local autologin path."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.account_providers.gemini_auth import (
    GeminiSignInFlowCapacityError,
    GeminiSignInFlowOutcome,
    GeminiSignInFlowStart,
    GeminiSignInFlowUnknownError,
)
from app.modules.autologin.local.antigravity_worker import (
    LocalAntigravityAuth,
    LocalAntigravitySignInFlow,
    build_local_antigravity_attempt_worker,
    onboard_local_antigravity,
)
from app.modules.autologin.local.driver import AttemptFailed
from app.modules.autologin.local.screens import PageSnapshot
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore
from app.modules.autologin.local.worker import AttemptWorker

pytestmark = pytest.mark.unit

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth?client_id=antigravity&state=s&code_challenge=c"
SUBJECT = "google-subject-1"
STATE = "a" * 64
CODE = "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345"
CALLBACK_URL = f"http://localhost:51121/oauth-callback?state={STATE}&code={CODE}"


class FakeAntigravityService:
    """Deterministic stand-in for the two service entry points."""

    def __init__(self) -> None:
        self.start_results: list[GeminiSignInFlowStart | Exception] = []
        self.complete_results: list[GeminiSignInFlowOutcome | Exception] = []
        self.start_calls = 0
        self.complete_calls: list[tuple[str, str, str]] = []

    async def start_flow(self) -> GeminiSignInFlowStart:
        self.start_calls += 1
        item = self.start_results.pop(0) if self.start_results else _start()
        if isinstance(item, Exception):
            raise item
        return item

    async def complete_flow(self, flow_id: str, code: str, state: str) -> GeminiSignInFlowOutcome:
        self.complete_calls.append((flow_id, code, state))
        item = self.complete_results.pop(0) if self.complete_results else _outcome({"status": "pending"})
        if isinstance(item, Exception):
            raise item
        return item


def _start() -> GeminiSignInFlowStart:
    return GeminiSignInFlowStart(flow_id="flow-1", authorization_url=AUTH_URL, expires_in_seconds=600)


def _outcome(item: dict) -> GeminiSignInFlowOutcome:
    return GeminiSignInFlowOutcome(flow_id="flow-1", **item)


class FakeBrowser:
    async def snapshot(self):
        return PageSnapshot(url=CALLBACK_URL, text="This site can't be reached", ready="complete")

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

    async def find_auth_code(self) -> str | None:
        raise AssertionError("Antigravity must use its pinned callback")

    async def find_oauth_callback(self) -> tuple[str, str] | None:
        return (CODE, STATE)

    async def phone_country(self, info) -> dict | None:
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
    n = store.create_account(EMAIL, provider="antigravity")
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


def _worker(store, n, attempt_id, service: FakeAntigravityService, browser=None) -> AttemptWorker:
    oauth_clock, oauth_sleep = _clocks()
    driver_clock, driver_sleep = _clocks()

    @asynccontextmanager
    async def factory():
        yield service

    return build_local_antigravity_attempt_worker(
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
async def test_success_publishes_the_url_and_lands_the_provider_link(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    service = FakeAntigravityService()
    service.complete_results = [
        _outcome({"status": "success", "account_key": SUBJECT, "account_created": True}),
    ]

    await _worker(store, n, attempt_id, service).run()

    state = store.load_state(n)
    assert state["state"] == "done"
    marker = store.view_onboarding(n)
    assert marker is not None
    assert marker["state"] == "done"
    assert marker["provider"] == "antigravity"
    assert marker["provider_account_key"] == SUBJECT
    assert store.current_attempt() is None
    # The driver handed the found pair to the service exactly once.
    assert service.complete_calls == [("flow-1", CODE, STATE)]
    account = store.get_account(n)
    assert account is not None
    assert account["email"] == EMAIL
    # Neither the code nor the state ever reaches the attempt state or marker.
    rendered = json.dumps(state) + json.dumps(marker)
    assert CODE not in rendered and STATE not in rendered


@pytest.mark.asyncio
async def test_start_publishes_the_authorization_url_without_a_user_code(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    service = FakeAntigravityService()
    oauth_clock, oauth_sleep = _clocks()

    @asynccontextmanager
    async def factory():
        yield service

    flow = LocalAntigravitySignInFlow(store, factory, clock=oauth_clock, sleep=oauth_sleep)
    device = await flow.start(n, attempt_id)

    assert isinstance(device, LocalAntigravityAuth)
    assert device.flow_id == "flow-1"
    assert device.authorization_url == AUTH_URL
    assert device.user_code == ""
    assert flow.submit_code(CODE, STATE) is True
    state = store.load_state(n)
    assert state["step"] == "authorization_url"
    assert state["verification_url"] == AUTH_URL
    assert state["expires_at"] == oauth_clock() + 600


@pytest.mark.asyncio
async def test_start_refuses_a_lost_attempt_and_a_second_pair(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    service = FakeAntigravityService()
    oauth_clock, oauth_sleep = _clocks()

    @asynccontextmanager
    async def factory():
        yield service

    flow = LocalAntigravitySignInFlow(store, factory, clock=oauth_clock, sleep=oauth_sleep)
    assert flow.submit_code(CODE, STATE) is False
    with pytest.raises(LocalAutologinConflictError):
        await flow.start(n, "other-attempt")
    device = await flow.start(n, attempt_id)
    assert flow.submit_code(CODE, STATE) is True
    assert flow.submit_code("4/0AbCdEfGhIjKlMnOpQrStUvWxYz-98765", "b" * 64) is False
    assert device.user_code == ""
    # The bounded slot keeps the first pair only.
    assert flow._handoff.take() == (CODE, STATE)
    assert flow._handoff.take() is None


@pytest.mark.asyncio
async def test_no_late_success_never_reaches_the_onboarding_link(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    service = FakeAntigravityService()
    service.complete_results = [_outcome({"status": "success", "account_key": SUBJECT, "account_created": True})]

    async def replace_attempt() -> None:
        assert store.finish_attempt(n, attempt_id, status="failed", step="cancelled")
        store.claim_attempt(n, manual=True)

    service_complete = service.complete_flow

    async def racing_complete(flow_id: str, code: str, state: str) -> GeminiSignInFlowOutcome:
        outcome = await service_complete(flow_id, code, state)
        await replace_attempt()
        return outcome

    service.complete_flow = racing_complete  # type: ignore[method-assign]

    with pytest.raises(LocalAutologinConflictError):
        await _worker(store, n, attempt_id, service).run()

    marker = store.view_onboarding(n)
    assert marker is not None and marker["state"] == "pending"


@pytest.mark.asyncio
async def test_terminal_outcomes_map_to_failure_codes(tmp_path) -> None:
    for error_code in ("state_mismatch", "code_rejected", "missing_refresh", "identity_failed", "antigravity_error"):
        store, n, attempt_id = _record(tmp_path)
        service = FakeAntigravityService()
        service.complete_results = [_outcome({"status": "error", "error_code": error_code, "error_message": "m"})]
        with pytest.raises(AttemptFailed) as exc_info:
            await _worker(store, n, attempt_id, service).run()
        assert exc_info.value.code == error_code
        assert exc_info.value.permanent is False
        pending = store.view_onboarding(n)
        assert pending is not None and pending["state"] == "pending"
        store.finish_attempt(n, attempt_id, status="failed", step=error_code)


@pytest.mark.asyncio
async def test_flow_budget_expiry_fails_the_attempt(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    service = FakeAntigravityService()
    service.complete_results = [_outcome({"status": "pending"})]
    oauth_clock, oauth_sleep = _clocks()

    async def big_sleep(seconds: float) -> None:
        nonlocal oauth_clock
        await oauth_sleep(seconds * 10_000)

    driver_clock, driver_sleep = _clocks()

    @asynccontextmanager
    async def factory():
        yield service

    oauth = LocalAntigravitySignInFlow(store, factory, clock=oauth_clock, sleep=big_sleep)
    worker = AttemptWorker(
        store,
        n,
        attempt_id,
        oauth,
        lambda user_code: _driver(store, n, attempt_id, FakeBrowser(), oauth, driver_clock, driver_sleep),
        lambda raw: onboard_local_antigravity(store, n, raw),
    )
    with pytest.raises(AttemptFailed) as exc_info:
        await worker.run()
    assert exc_info.value.code == "callback_missing"


def _driver(store, n, attempt_id, browser, oauth, driver_clock, driver_sleep):
    from app.modules.autologin.local.antigravity_driver import AntigravitySignInDriver

    return AntigravitySignInDriver(
        store,
        n,
        attempt_id,
        browser,
        submit_code=oauth.submit_code,
        clock=driver_clock,
        sleep=driver_sleep,
        authorization_url=AUTH_URL,
    )


@pytest.mark.asyncio
async def test_capacity_and_lost_flow_fail_without_secrets(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    service = FakeAntigravityService()
    service.start_results = [GeminiSignInFlowCapacityError()]
    with pytest.raises(AttemptFailed) as capacity_error:
        await _worker(store, n, attempt_id, service).run()
    assert capacity_error.value.code == "flow_capacity"

    store.finish_attempt(n, attempt_id, status="failed", step="flow_capacity")
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    service = FakeAntigravityService()
    service.complete_results = [GeminiSignInFlowUnknownError()]
    with pytest.raises(AttemptFailed) as lost_error:
        await _worker(store, n, attempt_id, service).run()
    assert lost_error.value.code == "flow_lost"
    lost_marker = store.view_onboarding(n)
    assert lost_marker is not None and lost_marker["state"] == "pending"


@pytest.mark.asyncio
async def test_rerun_of_the_same_identity_updates_the_single_row(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    raw = json.dumps({"provider": "antigravity", "account_key": SUBJECT, "account_created": True}).encode()
    first = await onboard_local_antigravity(store, n, raw)
    assert first == {"provider": "antigravity", "account_key": SUBJECT}

    second = await onboard_local_antigravity(
        store, n, json.dumps({"provider": "antigravity", "account_key": SUBJECT}).encode()
    )
    assert second == first
    marker = store.view_onboarding(n)
    assert marker is not None
    assert marker["provider_account_key"] == SUBJECT


async def test_onboarding_link_rejects_foreign_or_invalid_summaries(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    for bad_raw in (
        b"",
        b"x" * (17 * 1024),
        json.dumps({"provider": "gemini", "account_key": SUBJECT}).encode(),
        json.dumps({"provider": "antigravity", "account_key": "  "}).encode(),
        b"not json",
    ):
        with pytest.raises((ValueError, LookupError)):
            await onboard_local_antigravity(store, n, bad_raw)
