"""The local Grok autologin worker over the real onboarding service and store.

Drives the real ``AttemptWorker`` -> ``LocalGrokDeviceOAuthFlow`` ->
``GrokDeviceOnboardingService`` -> ``ProviderAccountRepository`` path with the
real test database, faking only the two xAI client entry points and the
browser automation, so the durable-token persistence, the subject-keyed
idempotent rerun and the secret-free surfaces are proven at the product seams.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import select

import app.modules.account_providers.grok_auth as grok_auth
from app.core.clients import grok
from app.core.clients.xai_oauth import (
    XAI_OAUTH_ERROR_MESSAGES,
    XaiDeviceCode,
    XaiDevicePending,
    XaiOAuthError,
    XaiTokens,
)
from app.core.crypto import TokenEncryptor
from app.db.models import ModelSource, ProviderAccount
from app.db.session import SessionLocal
from app.modules.autologin.local.driver import AttemptFailed
from app.modules.autologin.local.grok_worker import build_local_grok_attempt_worker
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot
from app.modules.autologin.local.store import LocalAutologinStore

pytestmark = pytest.mark.integration

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
SECRET = "JBSWY3DPEHPK3PXP"
USER_CODE = "ABCD-EFGH"
DEVICE_CODE = "grok-device-code-secret"
VERIFICATION_URL = "https://accounts.x.ai/device"
SUBJECT = "grok-subject-1"
ACCESS_TOKEN = "xai-access-token-secret"
REFRESH_TOKEN = "xai-refresh-token-secret"
ID_TOKEN = "xai-id-token-secret"
_EXPIRES_AT = datetime(2099, 1, 1, 12, 0, 0, tzinfo=timezone.utc).replace(tzinfo=None)
PLAINTEXT_SECRETS = (PASSWORD, SECRET, DEVICE_CODE, ACCESS_TOKEN, REFRESH_TOKEN, ID_TOKEN)


def _jwt(payload: dict[str, Any]) -> str:
    """A structurally valid unverified JWT carrying identity claims only."""
    head = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{head}.{body}.signature"


CLAIMED_ACCESS_TOKEN = _jwt({"sub": SUBJECT, "email": EMAIL, "exp": 1_900_000_000})

BLANK = PageSnapshot(url="about:blank", ready="complete")
DEVICE_PAGE = PageSnapshot(
    url=VERIFICATION_URL,
    text="Enter the device code shown in your terminal",
    ready="complete",
    inputs=(InputSnapshot(name="user_code"),),
)
CONSENT_PAGE = PageSnapshot(
    url="https://accounts.x.ai/authorize",
    text="Grok CLI wants to access your account",
    ready="complete",
    buttons=("Authorize Grok CLI",),
)
DONE_PAGE = PageSnapshot(
    url="https://accounts.x.ai/device/success",
    text="Authorization successful. You can close this window.",
    ready="complete",
)
SIGNIN_PAGES = [BLANK, DEVICE_PAGE, CONSENT_PAGE, DONE_PAGE]


class FakeBrowser:
    def __init__(self, store: LocalAutologinStore, n: int, pages: list[PageSnapshot]) -> None:
        self._store = store
        self._n = n
        self._pages = list(pages)
        self._current: PageSnapshot | None = None
        self.typed: list[str] = []
        self.state_snapshots: list[dict[str, Any]] = []

    async def snapshot(self) -> PageSnapshot:
        self.state_snapshots.append(dict(self._store.load_state(self._n)))
        if not self._pages:
            raise AssertionError("FakeBrowser ran out of scripted pages")
        self._current = self._pages.pop(0)
        return self._current

    async def goto(self, url: str) -> None:
        return None

    async def wait_ready(self) -> bool:
        return True

    async def click_texts(self, texts: list[str]) -> bool:
        return True

    async def focus(self, kind: str) -> bool:
        if self._current is not None:
            self._pages.insert(0, self._current)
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


class FakeXaiClient:
    """Deterministic stand-in for the two xAI OAuth client entry points."""

    def __init__(self) -> None:
        self.device_offer = XaiDeviceCode(
            device_code=DEVICE_CODE,
            user_code=USER_CODE,
            verification_url=VERIFICATION_URL,
            verification_url_complete=None,
            interval_seconds=5,
            expires_in_seconds=600,
        )
        self.poll_results: list[Any] = []
        self.start_kwargs: list[dict[str, Any]] = []
        self.poll_kwargs: list[dict[str, Any]] = []

    async def request_xai_device_code(self, **kwargs: Any) -> XaiDeviceCode:
        self.start_kwargs.append(kwargs)
        return self.device_offer

    async def poll_xai_device_token(self, **kwargs: Any) -> XaiTokens | XaiDevicePending:
        self.poll_kwargs.append(kwargs)
        assert isinstance(kwargs.get("device_code"), str)
        if self.poll_results:
            item = self.poll_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return XaiDevicePending(slow_down=False)


@pytest_asyncio.fixture(autouse=True)
async def _reset_grok_flow_store():
    await grok_auth._GROK_DEVICE_FLOW_STORE.reset()
    yield
    await grok_auth._GROK_DEVICE_FLOW_STORE.reset()


@pytest.fixture
def fake_xai(monkeypatch: pytest.MonkeyPatch) -> FakeXaiClient:
    fake = FakeXaiClient()
    monkeypatch.setattr(grok_auth, "request_xai_device_code", fake.request_xai_device_code)
    monkeypatch.setattr(grok_auth, "poll_xai_device_token", fake.poll_xai_device_token)

    async def catalog(**kwargs: Any) -> list[grok.GrokModelInfo]:
        assert kwargs["access_token"] == CLAIMED_ACCESS_TOKEN
        return [grok.GrokModelInfo("grok-worker", "Worker model")]

    monkeypatch.setattr(grok, "list_grok_models", catalog)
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


def _grok_record(tmp_path, store: LocalAutologinStore | None = None) -> tuple[LocalAutologinStore, int, str]:
    store = store or LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account(EMAIL, provider="grok")
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


def _tokens() -> XaiTokens:
    return XaiTokens(
        access_token=CLAIMED_ACCESS_TOKEN,
        refresh_token=REFRESH_TOKEN,
        expires_at=_EXPIRES_AT,
        scope="openid profile email",
        id_token=ID_TOKEN,
    )


def _worker(store: LocalAutologinStore, n: int, attempt_id: str, browser: FakeBrowser, **kwargs):
    driver_clock, driver_sleep, oauth_clock, oauth_sleep = _clocks()
    return build_local_grok_attempt_worker(
        store,
        n,
        attempt_id,
        browser,
        oauth_clock=oauth_clock,
        oauth_sleep=oauth_sleep,
        driver_clock=driver_clock,
        driver_sleep=driver_sleep,
        **kwargs,
    )


async def _grok_rows() -> list[ProviderAccount]:
    async with SessionLocal() as session:
        result = await session.execute(select(ProviderAccount).where(ProviderAccount.provider_key == "grok"))
        return list(result.scalars().all())


@pytest.mark.asyncio
async def test_success_persists_the_durable_tokens_under_the_subject_key(
    db_setup, tmp_path, fake_xai: FakeXaiClient, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    store, n, attempt_id = _grok_record(tmp_path)
    fake_xai.poll_results = [XaiDevicePending(slow_down=False), _tokens()]

    await _worker(store, n, attempt_id, FakeBrowser(store, n, SIGNIN_PAGES)).run()

    rows = await _grok_rows()
    assert len(rows) == 1
    row = rows[0]
    # The account key is the provider subject; the encrypted columns carry the
    # durable access/refresh/id tokens and nothing else is stored.
    assert row.account_key == SUBJECT
    assert row.identity_subject == SUBJECT
    assert row.email == EMAIL
    assert row.access_expires_at == _EXPIRES_AT
    async with SessionLocal() as session:
        source = (await session.scalars(select(ModelSource).where(ModelSource.kind == "grok_subscription"))).one()
        assert [model.model for model in source.models] == ["grok/grok-worker"]
    encryptor = TokenEncryptor()
    assert row.access_token_encrypted is not None and row.refresh_token_encrypted is not None
    assert row.id_token_encrypted is not None
    assert encryptor.decrypt(row.access_token_encrypted) == CLAIMED_ACCESS_TOKEN
    assert encryptor.decrypt(row.refresh_token_encrypted) == REFRESH_TOKEN
    assert encryptor.decrypt(row.id_token_encrypted) == ID_TOKEN

    marker = store.view_onboarding(n)
    assert marker is not None
    assert marker["state"] == "done"
    assert marker["provider"] == "grok"
    assert marker["provider_account_key"] == SUBJECT
    assert store.load_state(n)["state"] == "done"

    # Secret-free surfaces: browser-typed values stay credentials-side only,
    # and the state files, marker and captured logs carry no secret at all.
    rendered = json.dumps(store.load_state(n)) + json.dumps(marker) + caplog.text
    for secret in PLAINTEXT_SECRETS:
        assert secret not in rendered
    assert store.current_attempt() is None


@pytest.mark.asyncio
async def test_rerun_updates_the_same_provider_row_idempotently(db_setup, tmp_path, fake_xai: FakeXaiClient) -> None:
    store, n, attempt_id = _grok_record(tmp_path)
    fake_xai.poll_results = [_tokens()]
    await _worker(store, n, attempt_id, FakeBrowser(store, n, SIGNIN_PAGES)).run()

    store.finish_attempt(n, attempt_id, status="failed", step="reset")
    second = store.claim_attempt(n, manual=True)["attempt_id"]
    fake_xai.poll_results = [_tokens()]
    await _worker(store, n, second, FakeBrowser(store, n, SIGNIN_PAGES)).run()

    # Two device authorizations; both land on the one subject-keyed row and the
    # duplicate-identity protection stays intact (same key, in-place update).
    assert len(fake_xai.start_kwargs) == 2
    flows = list(grok_auth._GROK_DEVICE_FLOW_STORE._flows.values())
    assert [flow.account_key for flow in flows] == [SUBJECT, SUBJECT]
    rows = await _grok_rows()
    assert len(rows) == 1
    assert rows[0].account_key == SUBJECT
    rerun_marker = store.view_onboarding(n)
    assert rerun_marker is not None and rerun_marker["provider_account_key"] == SUBJECT


@pytest.mark.asyncio
async def test_denied_authorization_writes_nothing(db_setup, tmp_path, fake_xai: FakeXaiClient) -> None:
    store, n, attempt_id = _grok_record(tmp_path)
    fake_xai.poll_results = [
        XaiOAuthError("access_denied", XAI_OAUTH_ERROR_MESSAGES["access_denied"]),
    ]

    with pytest.raises(AttemptFailed, match="denied"):
        await _worker(store, n, attempt_id, FakeBrowser(store, n, SIGNIN_PAGES)).run()

    assert await _grok_rows() == []
    pending_marker = store.view_onboarding(n)
    assert pending_marker is not None and pending_marker["state"] == "pending"
    state = store.load_state(n)
    for secret in PLAINTEXT_SECRETS:
        assert secret not in json.dumps(state)
    store.finish_attempt(n, attempt_id, status="failed", step="authorization_denied")


@pytest.mark.asyncio
async def test_direct_password_sso_persists_tokens_and_model_source(
    db_setup, tmp_path, fake_xai: FakeXaiClient, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    store, n, attempt_id = _grok_record(tmp_path)
    store.update_sms_settings(yescaptcha_key="test-key")
    client = SimpleNamespace(authorize=AsyncMock(return_value=_tokens()))
    browser = FakeBrowser(store, n, [])

    await _worker(
        store,
        n,
        attempt_id,
        browser,
        password_client_factory=lambda _: client,
    ).run()

    client.authorize.assert_awaited_once_with(EMAIL, PASSWORD)
    rows = await _grok_rows()
    assert len(rows) == 1
    row = rows[0]
    assert row.account_key == SUBJECT
    encryptor = TokenEncryptor()
    assert encryptor.decrypt(row.access_token_encrypted) == CLAIMED_ACCESS_TOKEN
    assert row.refresh_token_encrypted is not None
    assert row.id_token_encrypted is not None
    assert encryptor.decrypt(row.refresh_token_encrypted) == REFRESH_TOKEN
    assert encryptor.decrypt(row.id_token_encrypted) == ID_TOKEN
    async with SessionLocal() as session:
        source = (await session.scalars(select(ModelSource).where(ModelSource.kind == "grok_subscription"))).one()
        assert [model.model for model in source.models] == ["grok/grok-worker"]
    assert store.load_state(n)["state"] == "done"
    onboarding = store.view_onboarding(n)
    assert onboarding is not None
    assert onboarding["state"] == "done"
    assert browser.typed == []
    rendered = json.dumps(store.load_state(n)) + caplog.text
    for secret in PLAINTEXT_SECRETS + ("test-key",):
        assert secret not in rendered
