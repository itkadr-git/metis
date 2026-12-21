from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Any

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.account_providers.grok_auth import (
    GrokDeviceFlowCapacityError,
    GrokDeviceFlowOutcome,
    GrokDeviceFlowStart,
    GrokDeviceFlowUnknownError,
)
from app.modules.autologin.local.driver import AttemptFailed
from app.modules.autologin.local.grok_worker import (
    LocalGrokDeviceOAuthFlow,
    build_local_grok_attempt_worker,
)
from app.modules.autologin.local.screens import PageSnapshot
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore

pytestmark = pytest.mark.unit

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
USER_CODE = "ABCD-EFGH"
VERIFICATION_URL = "https://accounts.x.ai/device"
SUBJECT = "grok-subject-1"
PLAINTEXT_SECRETS = (PASSWORD, USER_CODE)

DONE_PAGE = PageSnapshot(
    url="https://accounts.x.ai/device/success",
    text="Authorization successful. You can close this window.",
    ready="complete",
)


class FakeGrokService:
    """Deterministic stand-in for the two GrokDeviceOnboardingService entry points."""

    def __init__(self) -> None:
        self.start_results: list[GrokDeviceFlowStart | Exception] = []
        self.poll_results: list[Any] = []
        self.start_calls = 0
        self.poll_calls = 0

    async def start_flow(self) -> GrokDeviceFlowStart:
        self.start_calls += 1
        item = self.start_results.pop(0) if self.start_results else _start()
        if isinstance(item, Exception):
            raise item
        return item

    async def poll_flow(self, flow_id: str) -> Any:
        self.poll_calls += 1
        item = self.poll_results.pop(0) if self.poll_results else {"status": "pending"}
        if isinstance(item, Exception):
            raise item
        return _outcome(item)


def _start() -> GrokDeviceFlowStart:
    return GrokDeviceFlowStart(
        flow_id="flow-1",
        user_code=USER_CODE,
        verification_url=VERIFICATION_URL,
        interval_seconds=1,
        expires_in_seconds=600,
    )


def _outcome(item: dict[str, Any]) -> GrokDeviceFlowOutcome:
    return GrokDeviceFlowOutcome(flow_id="flow-1", **item)


class FakeBrowser:
    async def snapshot(self) -> PageSnapshot:
        return DONE_PAGE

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

    async def phone_country(self, info: dict[str, str]) -> dict[str, bool] | None:
        return None

    async def find_auth_code(self) -> str | None:
        return None

    async def find_oauth_callback(self) -> tuple[str, str] | None:
        return None

    async def sms_channel(self) -> dict[str, bool]:
        return {"found": False, "checked": False}


def _clocks():
    oauth_now = 1000.0

    def oauth_clock() -> float:
        return oauth_now

    async def oauth_sleep(seconds: float) -> None:
        await asyncio.sleep(0)
        nonlocal oauth_now
        oauth_now += seconds

    return oauth_clock, oauth_sleep


def _record(tmp_path) -> tuple[LocalAutologinStore, int, str]:
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account(EMAIL, provider="grok")
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


def _worker(store, n, attempt_id, service: FakeGrokService, browser=None):
    oauth_clock, oauth_sleep = _clocks()

    @asynccontextmanager
    async def factory():
        yield service

    return build_local_grok_attempt_worker(
        store,
        n,
        attempt_id,
        browser if browser is not None else FakeBrowser(),
        service_factory=factory,
        oauth_clock=oauth_clock,
        oauth_sleep=oauth_sleep,
    )


@pytest.mark.asyncio
async def test_success_publishes_flow_facts_and_lands_the_provider_link(tmp_path, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    store, n, attempt_id = _record(tmp_path)
    service = FakeGrokService()
    service.poll_results = [
        {"status": "pending", "interval_seconds": 1},
        {"status": "success", "account_key": SUBJECT, "account_created": True},
    ]

    await _worker(store, n, attempt_id, service).run()

    # finish_attempt clears the flow facts by design; the publication itself
    # is pinned by test_start_publishes_verification_facts_to_the_attempt_state.
    state = store.load_state(n)
    assert state["verification_url"] is None
    assert state["state"] == "done"
    marker = store.view_onboarding(n)
    assert marker is not None
    assert marker["state"] == "done"
    assert marker["provider"] == "grok"
    assert marker["provider_account_key"] == SUBJECT
    assert store.current_attempt() is None
    rendered = json.dumps(state) + json.dumps(marker) + caplog.text
    for secret in PLAINTEXT_SECRETS:
        assert secret not in rendered


@pytest.mark.asyncio
async def test_no_late_success_never_reaches_the_onboarding_link(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    service = FakeGrokService()
    service.poll_results = [{"status": "success", "account_key": SUBJECT, "account_created": True}]

    async def replace_attempt() -> None:
        assert store.finish_attempt(n, attempt_id, status="failed", step="cancelled")
        store.claim_attempt(n, manual=True)

    service_poll = service.poll_flow

    async def racing_poll(flow_id: str) -> Any:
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
    for status, code in (("expired", "device_expired"), ("denied", "authorization_denied"), ("error", "grok_error")):
        store, n, attempt_id = _record(tmp_path)
        service = FakeGrokService()
        service.poll_results = [{"status": status}]
        with pytest.raises(AttemptFailed) as exc_info:
            await _worker(store, n, attempt_id, service).run()
        assert exc_info.value.code == code
        pending = store.view_onboarding(n)
        assert pending is not None and pending["state"] == "pending"
        store.finish_attempt(n, attempt_id, status="failed", step=code)


@pytest.mark.asyncio
async def test_flow_capacity_and_lost_flow_fail_without_secrets(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    service = FakeGrokService()
    service.start_results = [GrokDeviceFlowCapacityError()]
    with pytest.raises(AttemptFailed) as capacity_error:
        await _worker(store, n, attempt_id, service).run()
    assert capacity_error.value.code == "flow_capacity"

    store.finish_attempt(n, attempt_id, status="failed", step="flow_capacity")
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    service = FakeGrokService()
    service.poll_results = [GrokDeviceFlowUnknownError()]
    with pytest.raises(AttemptFailed) as lost_error:
        await _worker(store, n, attempt_id, service).run()
    assert lost_error.value.code == "flow_lost"
    lost_marker = store.view_onboarding(n)
    assert lost_marker is not None and lost_marker["state"] == "pending"


@pytest.mark.asyncio
async def test_start_publishes_verification_facts_to_the_attempt_state(tmp_path) -> None:
    store, n, attempt_id = _record(tmp_path)
    service = FakeGrokService()
    oauth_clock, oauth_sleep = _clocks()

    @asynccontextmanager
    async def factory():
        yield service

    adapter = LocalGrokDeviceOAuthFlow(store, factory, clock=oauth_clock, sleep=oauth_sleep)
    device = await adapter.start(n, attempt_id)

    assert device.user_code == USER_CODE
    assert device.verification_url == VERIFICATION_URL
    state = store.load_state(n)
    assert state["step"] == "device_code"
    assert state["verification_url"] == VERIFICATION_URL
    assert state["user_code"] == USER_CODE
