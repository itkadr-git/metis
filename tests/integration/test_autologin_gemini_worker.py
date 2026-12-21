"""The local Gemini autologin worker over the real onboarding service and store.

Drives the real ``AttemptWorker`` -> ``LocalGeminiSignInFlow`` ->
``GeminiSignInOnboardingService`` -> ``ProviderAccountRepository`` path with
the real test database, faking only the two Google client entry points (the
authorization-code exchange and the userinfo proof) and the browser
automation, so the durable-token persistence, the subject-keyed idempotent
rerun, the duplicate-identity protection, the atomicity of the
missing-refresh and identity failures, the cancellation and no-late-success
behavior, and the secret-free surfaces are proven at the product seams.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import select

import app.modules.account_providers.gemini_auth as gemini_auth
from app.core.clients.google_oauth import GoogleOAuthError, GoogleTokens, GoogleUserIdentity
from app.core.crypto import TokenEncryptor
from app.db.models import ProviderAccount
from app.db.session import SessionLocal
from app.modules.autologin.local.driver import AttemptFailed
from app.modules.autologin.local.gemini_worker import build_local_gemini_attempt_worker
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore

pytestmark = pytest.mark.integration

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
AUTH_URL = (
    "https://accounts.google.com/o/oauth2/v2/auth"
    "?client_id=x&state=s&code_challenge=c&redirect_uri=https%3A%2F%2Fcodeassist.google.com%2Fauthcode"
)
SUBJECT = "google-subject-1"
ACCESS_TOKEN = "google-access-token-secret"
REFRESH_TOKEN = "1//google-refresh-token-secret"
AUTH_CODE = "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345"
PLAINTEXT_SECRETS = (PASSWORD, AUTH_CODE, ACCESS_TOKEN, REFRESH_TOKEN)

EMAIL_PAGE = PageSnapshot(
    url="https://accounts.google.com/o/oauth2/v2/auth",
    text="Sign in",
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
AUTHCODE_PAGE = PageSnapshot(
    url="https://codeassist.google.com/authcode?code=4%2Ffixture",
    text="Sign-in code",
    ready="complete",
)


class FakeBrowser:
    """Walks the standard Google screens as the driver acts on them."""

    def __init__(self) -> None:
        self.page: PageSnapshot = PageSnapshot(url="about:blank", ready="complete")
        self.typed: list[str] = []

    async def snapshot(self) -> PageSnapshot:
        return self.page

    async def goto(self, url: str) -> None:
        self.page = EMAIL_PAGE

    async def wait_ready(self) -> bool:
        return True

    async def click_texts(self, texts: list[str]) -> bool:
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
            self.page = AUTHCODE_PAGE
        return True

    async def key(self, key: str) -> None:
        return None

    async def scroll(self, dy: int) -> None:
        return None

    async def find_auth_code(self) -> str | None:
        return AUTH_CODE

    async def find_oauth_callback(self) -> tuple[str, str] | None:
        return None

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


class FakeGoogleClient:
    """Deterministic stand-in for the two Google client entry points.

    ``exchange_gate`` holds one exchange in flight until the attempt task
    cancels it (the cancellation scenario); the result lists replay canned
    answers and exceptions.
    """

    def __init__(self) -> None:
        self.exchange_results: list[GoogleTokens | Exception] = []
        self.identity_results: list[GoogleUserIdentity | Exception] = []
        self.exchange_gate: asyncio.Event | None = None
        self.exchange_kwargs: list[dict[str, Any]] = []
        self.identity_kwargs: list[dict[str, Any]] = []

    async def exchange(self, **kwargs: Any) -> GoogleTokens:
        self.exchange_kwargs.append({"allow_direct_egress": kwargs.get("allow_direct_egress")})
        assert isinstance(kwargs.get("code"), str) and kwargs["code"]
        assert isinstance(kwargs.get("code_verifier"), str) and kwargs["code_verifier"]
        if self.exchange_gate is not None:
            await self.exchange_gate.wait()
        if self.exchange_results:
            item = self.exchange_results.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return _tokens()

    async def identity(self, **kwargs: Any) -> GoogleUserIdentity:
        self.identity_kwargs.append({"allow_direct_egress": kwargs.get("allow_direct_egress")})
        assert isinstance(kwargs.get("access_token"), str) and kwargs["access_token"]
        if self.identity_results:
            item = self.identity_results.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return GoogleUserIdentity(subject=SUBJECT, email=EMAIL, name="First Example")


def _tokens(*, refresh_token: str | None = REFRESH_TOKEN) -> GoogleTokens:
    return GoogleTokens(
        access_token=ACCESS_TOKEN,
        refresh_token=refresh_token,
        expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1),
        scope="email",
    )


@pytest.fixture
def fake_google(monkeypatch: pytest.MonkeyPatch) -> FakeGoogleClient:
    fake = FakeGoogleClient()
    monkeypatch.setattr(gemini_auth, "exchange_google_authorization_code", fake.exchange)
    monkeypatch.setattr(gemini_auth, "fetch_google_user_identity", fake.identity)
    return fake


@pytest_asyncio.fixture(autouse=True)
async def _reset_gemini_flow_store():
    await gemini_auth._GEMINI_SIGN_IN_FLOW_STORE.reset()
    yield
    await gemini_auth._GEMINI_SIGN_IN_FLOW_STORE.reset()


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


def _record(tmp_path, store: LocalAutologinStore | None = None) -> tuple[LocalAutologinStore, int, str]:
    store = store or LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account(EMAIL, provider="gemini")
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


def _worker(store: LocalAutologinStore, n: int, attempt_id: str, browser: FakeBrowser):
    driver_clock, driver_sleep, oauth_clock, oauth_sleep = _clocks()
    return build_local_gemini_attempt_worker(
        store,
        n,
        attempt_id,
        browser,
        oauth_clock=oauth_clock,
        oauth_sleep=oauth_sleep,
        driver_clock=driver_clock,
        driver_sleep=driver_sleep,
    )


async def _gemini_rows() -> list[ProviderAccount]:
    async with SessionLocal() as session:
        result = await session.execute(select(ProviderAccount).where(ProviderAccount.provider_key == "gemini"))
        return list(result.scalars().all())


@pytest.mark.asyncio
async def test_success_persists_the_durable_tokens_under_the_subject_key(
    db_setup, tmp_path, fake_google: FakeGoogleClient, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    store, n, attempt_id = _record(tmp_path)

    await _worker(store, n, attempt_id, FakeBrowser()).run()

    rows = await _gemini_rows()
    assert len(rows) == 1
    row = rows[0]
    # The account key is the Google subject; the encrypted columns carry the
    # durable access/refresh tokens and nothing else is stored.
    assert row.account_key == SUBJECT
    assert row.identity_subject == SUBJECT
    assert row.email == EMAIL
    assert row.state == "active"
    encryptor = TokenEncryptor()
    assert row.access_token_encrypted is not None and row.refresh_token_encrypted is not None
    assert encryptor.decrypt(row.access_token_encrypted) == ACCESS_TOKEN
    assert encryptor.decrypt(row.refresh_token_encrypted) == REFRESH_TOKEN

    marker = store.view_onboarding(n)
    assert marker is not None
    assert marker["state"] == "done"
    assert marker["provider"] == "gemini"
    assert marker["provider_account_key"] == SUBJECT
    assert store.load_state(n)["state"] == "done"

    # Secret-free surfaces: the typed values, the found code and the tokens
    # stay browser-side only; the state files, marker and captured logs carry
    # no secret at all.
    rendered = json.dumps(store.load_state(n)) + json.dumps(marker) + caplog.text
    for secret in PLAINTEXT_SECRETS:
        assert secret not in rendered
    assert store.current_attempt() is None
    # The exchange and userinfo calls carry the direct-egress opt-in.
    assert fake_google.exchange_kwargs[0]["allow_direct_egress"] is True
    assert fake_google.identity_kwargs[0]["allow_direct_egress"] is True


@pytest.mark.asyncio
async def test_rerun_updates_the_same_provider_row_idempotently(
    db_setup, tmp_path, fake_google: FakeGoogleClient
) -> None:
    store, n, attempt_id = _record(tmp_path)
    await _worker(store, n, attempt_id, FakeBrowser()).run()

    store.finish_attempt(n, attempt_id, status="failed", step="reset")
    second = store.claim_attempt(n, manual=True)["attempt_id"]
    await _worker(store, n, second, FakeBrowser()).run()

    rows = await _gemini_rows()
    assert len(rows) == 1
    assert rows[0].account_key == SUBJECT
    rerun_marker = store.view_onboarding(n)
    assert rerun_marker is not None and rerun_marker["provider_account_key"] == SUBJECT


@pytest.mark.asyncio
async def test_duplicate_identity_claim_writes_nothing(db_setup, tmp_path, fake_google: FakeGoogleClient) -> None:
    from app.modules.account_providers.onboarding import (
        ProviderAccountImport,
        ProviderAccountOnboardingService,
    )
    from app.modules.account_providers.repository import ProviderAccountRepository

    # An existing row claims the subject under a different (operator-chosen)
    # account key -- the API-key onboarding path's own identity.
    async with SessionLocal() as session:
        onboarding = ProviderAccountOnboardingService(ProviderAccountRepository(session, TokenEncryptor()))
        await onboarding.onboard_account(
            ProviderAccountImport(
                provider_key="gemini",
                account_key="manual-key",
                access_token="existing-access-secret",
                refresh_token="1//existing-refresh-secret",
                identity_subject=SUBJECT,
            )
        )

    store, n, attempt_id = _record(tmp_path)
    with pytest.raises(AttemptFailed):
        await _worker(store, n, attempt_id, FakeBrowser()).run()

    rows = await _gemini_rows()
    assert [row.account_key for row in rows] == ["manual-key"]
    pending = store.view_onboarding(n)
    assert pending is not None and pending["state"] == "pending"


@pytest.mark.asyncio
async def test_missing_refresh_token_writes_nothing(db_setup, tmp_path, fake_google: FakeGoogleClient) -> None:
    fake_google.exchange_results = [_tokens(refresh_token=None)]
    store, n, attempt_id = _record(tmp_path)
    with pytest.raises(AttemptFailed) as error:
        await _worker(store, n, attempt_id, FakeBrowser()).run()
    assert error.value.code == "missing_refresh"

    assert await _gemini_rows() == []
    pending = store.view_onboarding(n)
    assert pending is not None and pending["state"] == "pending"
    state = store.load_state(n)
    for secret in PLAINTEXT_SECRETS:
        assert secret not in json.dumps(state)


@pytest.mark.asyncio
async def test_identity_proof_failure_writes_nothing(db_setup, tmp_path, fake_google: FakeGoogleClient) -> None:
    identity_error: Exception = GoogleOAuthError("invalid_token", "Google access token was rejected")
    fake_google.identity_results = [identity_error]
    store, n, attempt_id = _record(tmp_path)
    with pytest.raises(AttemptFailed) as error:
        await _worker(store, n, attempt_id, FakeBrowser()).run()
    assert error.value.code == "identity_failed"

    assert await _gemini_rows() == []
    pending = store.view_onboarding(n)
    assert pending is not None and pending["state"] == "pending"
    state = store.load_state(n)
    for secret in PLAINTEXT_SECRETS:
        assert secret not in json.dumps(state)


@pytest.mark.asyncio
async def test_cancelled_attempt_cancels_the_pending_exchange(
    db_setup, tmp_path, fake_google: FakeGoogleClient
) -> None:
    store, n, attempt_id = _record(tmp_path)

    fake_google.exchange_gate = asyncio.Event()
    task = asyncio.create_task(_worker(store, n, attempt_id, FakeBrowser()).run())
    while not fake_google.exchange_kwargs:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # The in-flight exchange was cancelled before anything was persisted.
    assert await _gemini_rows() == []
    pending = store.view_onboarding(n)
    assert pending is not None and pending["state"] == "pending"


@pytest.mark.asyncio
async def test_a_late_success_is_dropped(
    db_setup, tmp_path, fake_google: FakeGoogleClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, n, attempt_id = _record(tmp_path)
    original_exchange = fake_google.exchange

    async def racing_exchange(**kwargs: Any) -> GoogleTokens:
        tokens = await original_exchange(**kwargs)
        # The attempt loses its ownership while the completion is running.
        assert store.finish_attempt(n, attempt_id, status="failed", step="cancelled")
        store.claim_attempt(n, manual=True)
        return tokens

    # The service resolved the client entry point at import time; rebind the
    # module attribute so the racing completion is the one that runs.
    monkeypatch.setattr(gemini_auth, "exchange_google_authorization_code", racing_exchange)

    with pytest.raises(LocalAutologinConflictError):
        await _worker(store, n, attempt_id, FakeBrowser()).run()

    # The summary never reached the onboarding link: the marker stays
    # pending, and the record's email stays untouched by the dropped run.
    marker = store.view_onboarding(n)
    assert marker is not None and marker["state"] == "pending"
    assert store.load_state(n)["attempt_id"] != attempt_id
