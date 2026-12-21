"""The local Copilot autologin worker over the real onboarding service and store.

Drives the real ``AttemptWorker`` -> ``LocalCopilotDeviceOAuthFlow`` ->
``CopilotDeviceOnboardingService`` -> ``ProviderAccountRepository`` path with
the real test database, faking only the three GitHub/Copilot client entry
points and the browser automation, so the durable-token persistence, the
proof-failure atomicity and the secret-free surfaces are proven at the
product seams.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import select

import app.modules.account_providers.copilot_auth as copilot_auth
from app.core.clients.copilot_oauth import (
    COPILOT_OAUTH_ERROR_MESSAGES,
    CopilotDeviceCode,
    CopilotDevicePending,
    CopilotOAuthError,
    CopilotSessionToken,
    GitHubTokens,
)
from app.core.crypto import TokenEncryptor
from app.db.models import ProviderAccount
from app.db.session import SessionLocal
from app.modules.autologin.local.copilot_worker import build_local_copilot_attempt_worker, copilot_account_key_for
from app.modules.autologin.local.driver import AttemptFailed
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot
from app.modules.autologin.local.store import LocalAutologinStore

pytestmark = pytest.mark.integration

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
SECRET = "JBSWY3DPEHPK3PXP"
USER_CODE = "ABCD-EFGH"
DEVICE_CODE = "copilot-device-code-secret"
GITHUB_TOKEN = "ghu_durable-token-secret"
SESSION_TOKEN = "copilot-session-token-secret"
SESSION_EXPIRES_AT = datetime(2026, 1, 1, 12, 0, 0)
PLAINTEXT_SECRETS = (PASSWORD, SECRET, DEVICE_CODE, GITHUB_TOKEN, SESSION_TOKEN)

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
SIGNIN_PAGES = [BLANK, DEVICE_PAGE, DEVICE_PAGE, CONSENT_PAGE, DONE_PAGE]


class FakeBrowser:
    def __init__(self, store: LocalAutologinStore, n: int, pages: list[PageSnapshot]) -> None:
        self._store = store
        self._n = n
        self._pages = list(pages)
        self.typed: list[str] = []
        self.state_snapshots: list[dict[str, Any]] = []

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


class FakeCopilotClient:
    """Deterministic stand-in for the three Copilot OAuth client entry points."""

    def __init__(self) -> None:
        self.device_offer = CopilotDeviceCode(
            device_code=DEVICE_CODE,
            user_code=USER_CODE,
            verification_url="https://github.com/login/device",
            verification_url_complete=None,
            interval_seconds=5,
            expires_in_seconds=600,
        )
        self.poll_results: list[Any] = []
        self.exchange_results: list[Any] = []
        self.start_kwargs: list[dict[str, Any]] = []
        self.poll_kwargs: list[dict[str, Any]] = []
        self.exchange_kwargs: list[dict[str, Any]] = []

    async def request_github_device_code(self, **kwargs: Any) -> CopilotDeviceCode:
        self.start_kwargs.append(kwargs)
        return self.device_offer

    async def poll_github_device_token(self, **kwargs: Any) -> GitHubTokens | CopilotDevicePending:
        self.poll_kwargs.append(kwargs)
        assert isinstance(kwargs.get("device_code"), str)
        if self.poll_results:
            item = self.poll_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return CopilotDevicePending(slow_down=False)

    async def exchange_copilot_session_token(self, **kwargs: Any) -> CopilotSessionToken:
        self.exchange_kwargs.append(kwargs)
        assert isinstance(kwargs.get("github_token"), str)
        if self.exchange_results:
            item = self.exchange_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return CopilotSessionToken(
            token=SESSION_TOKEN,
            expires_at=SESSION_EXPIRES_AT,
            refresh_in_seconds=1500,
            api_endpoint="https://api.github.com",
        )


@pytest_asyncio.fixture(autouse=True)
async def _reset_copilot_flow_store():
    await copilot_auth._COPILOT_DEVICE_FLOW_STORE.reset()
    yield
    await copilot_auth._COPILOT_DEVICE_FLOW_STORE.reset()


@pytest.fixture
def fake_copilot(monkeypatch: pytest.MonkeyPatch) -> FakeCopilotClient:
    fake = FakeCopilotClient()
    monkeypatch.setattr(copilot_auth, "request_github_device_code", fake.request_github_device_code)
    monkeypatch.setattr(copilot_auth, "poll_github_device_token", fake.poll_github_device_token)
    monkeypatch.setattr(copilot_auth, "exchange_copilot_session_token", fake.exchange_copilot_session_token)
    return fake


def _clocks():
    driver_now = 0.0
    oauth_now = 1000.0

    def driver_clock() -> float:
        return driver_now

    async def driver_sleep(seconds: float) -> None:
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


def _copilot_record(tmp_path, store: LocalAutologinStore | None = None) -> tuple[LocalAutologinStore, int, str]:
    store = store or LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account(EMAIL, provider="github_copilot")
    store.save_credentials(n, email=EMAIL, password=PASSWORD, totp_secret=SECRET)
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


def _worker(store: LocalAutologinStore, n: int, attempt_id: str, browser: FakeBrowser):
    driver_clock, driver_sleep, oauth_clock, oauth_sleep = _clocks()
    return build_local_copilot_attempt_worker(
        store,
        n,
        attempt_id,
        browser,
        oauth_clock=oauth_clock,
        oauth_sleep=oauth_sleep,
        driver_clock=driver_clock,
        driver_sleep=driver_sleep,
    )


async def _copilot_rows() -> list[ProviderAccount]:
    async with SessionLocal() as session:
        result = await session.execute(select(ProviderAccount).where(ProviderAccount.provider_key == "github_copilot"))
        return list(result.scalars().all())


@pytest.mark.asyncio
async def test_success_persists_only_the_durable_github_token(
    db_setup, tmp_path, fake_copilot: FakeCopilotClient, caplog
) -> None:
    store, n, attempt_id = _copilot_record(tmp_path)
    fake_copilot.poll_results = [
        GitHubTokens(github_token=GITHUB_TOKEN, token_type="bearer", scope="read:user", refresh_token=None)
    ]
    caplog.set_level(logging.DEBUG)

    await _worker(store, n, attempt_id, FakeBrowser(store, n, SIGNIN_PAGES)).run()

    rows = await _copilot_rows()
    assert len(rows) == 1
    row = rows[0]
    assert row.account_key == copilot_account_key_for(n)
    assert row.identity_subject is None
    assert row.refresh_token_encrypted is None
    assert GITHUB_TOKEN.encode() not in row.access_token_encrypted
    assert TokenEncryptor().decrypt(row.access_token_encrypted) == GITHUB_TOKEN

    marker = store.view_onboarding(n)
    assert marker is not None
    assert marker["state"] == "done"
    assert marker["provider"] == "github_copilot"
    assert marker["provider_account_key"] == copilot_account_key_for(n)
    assert store.load_state(n)["state"] == "done"

    # Secret-free surfaces: state files, marker, captured logs.
    rendered = json.dumps(store.load_state(n)) + json.dumps(marker) + caplog.text
    for secret in PLAINTEXT_SECRETS:
        assert secret not in rendered
    assert store.current_attempt() is None


@pytest.mark.asyncio
async def test_proof_failure_leaves_the_store_untouched(db_setup, tmp_path, fake_copilot: FakeCopilotClient) -> None:
    store, n, attempt_id = _copilot_record(tmp_path)
    fake_copilot.poll_results = [
        GitHubTokens(github_token=GITHUB_TOKEN, token_type="bearer", scope="read:user", refresh_token=None)
    ]
    fake_copilot.exchange_results = [
        CopilotOAuthError("bad_credentials", COPILOT_OAUTH_ERROR_MESSAGES["bad_credentials"])
    ]

    with pytest.raises(AttemptFailed, match=COPILOT_OAUTH_ERROR_MESSAGES["bad_credentials"]):
        await _worker(store, n, attempt_id, FakeBrowser(store, n, SIGNIN_PAGES)).run()

    assert await _copilot_rows() == []
    pending_marker = store.view_onboarding(n)
    assert pending_marker is not None and pending_marker["state"] == "pending"
    assert store.current_attempt() == {"n": n, "attempt_id": attempt_id}
    state = store.load_state(n)
    for secret in PLAINTEXT_SECRETS:
        assert secret not in json.dumps(state)
    store.finish_attempt(n, attempt_id, status="failed", step="copilot_error")


@pytest.mark.asyncio
async def test_rerun_updates_the_same_provider_record(db_setup, tmp_path, fake_copilot: FakeCopilotClient) -> None:
    tokens = GitHubTokens(github_token=GITHUB_TOKEN, token_type="bearer", scope="read:user", refresh_token=None)
    store, n, attempt_id = _copilot_record(tmp_path)
    fake_copilot.poll_results = [tokens]
    await _worker(store, n, attempt_id, FakeBrowser(store, n, SIGNIN_PAGES)).run()

    store.finish_attempt(n, attempt_id, status="failed", step="reset")
    second = store.claim_attempt(n, manual=True)["attempt_id"]
    fake_copilot.poll_results = [tokens]
    await _worker(store, n, second, FakeBrowser(store, n, SIGNIN_PAGES)).run()

    key = copilot_account_key_for(n)
    # Two device authorizations, both under the record's one stable key.
    assert len(fake_copilot.start_kwargs) == 2
    flows = list(copilot_auth._COPILOT_DEVICE_FLOW_STORE._flows.values())
    assert [flow.account_key for flow in flows] == [key, key]
    rows = await _copilot_rows()
    assert len(rows) == 1
    assert rows[0].account_key == key
    rerun_marker = store.view_onboarding(n)
    assert rerun_marker is not None and rerun_marker["provider_account_key"] == key
