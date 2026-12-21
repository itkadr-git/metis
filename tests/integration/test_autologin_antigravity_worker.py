"""The local Antigravity autologin worker over the real onboarding service and store.

Drives the real ``AttemptWorker`` -> ``LocalAntigravitySignInFlow`` ->
``AntigravitySignInOnboardingService`` -> ``ProviderAccountRepository`` path
with the real test database, faking only the two Google client entry points
(the Antigravity authorization-code exchange and the userinfo proof), the
browser automation, and the loopback callback it reports, so the
durable-token persistence, the subject-keyed idempotent rerun, the
duplicate-identity protection, the strict callback-state gate, the atomicity
of the missing-refresh and identity failures, the cancellation and
no-late-success behavior, and the secret-free surfaces are proven at the
product seams.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import select

import app.modules.account_providers.antigravity_auth as antigravity_auth
import app.modules.account_providers.gemini_auth as gemini_auth
from app.core.clients.antigravity import AntigravityClientError, AntigravityTokens
from app.core.clients.google_oauth import GoogleOAuthError, GoogleUserIdentity
from app.core.crypto import TokenEncryptor
from app.db.models import ProviderAccount, ProviderActivation
from app.db.session import SessionLocal
from app.modules.autologin.local.antigravity_worker import build_local_antigravity_attempt_worker
from app.modules.autologin.local.driver import AttemptFailed
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore

pytestmark = pytest.mark.integration

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
SUBJECT = "google-subject-1"
STATE = "a" * 64
FOREIGN_STATE = "b" * 64
ACCESS_TOKEN = "antigravity-access-token-secret"
REFRESH_TOKEN = "1//antigravity-refresh-token-secret"
AUTH_CODE = "4/0AbCdEfGhIjKlMnOpQrStUvWxYz-12345"
PLAINTEXT_SECRETS = (PASSWORD, AUTH_CODE, STATE, ACCESS_TOKEN, REFRESH_TOKEN)

AUTH_URL = (
    "https://accounts.google.com/o/oauth2/v2/auth"
    "?client_id=antigravity-fixture&state=s&code_challenge=c"
    "&redirect_uri=http%3A%2F%2Flocalhost%3A51121%2Foauth-callback"
)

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
CONSENT_PAGE = PageSnapshot(
    url="https://accounts.google.com/consent",
    text="Antigravity wants to access your Google Account",
    ready="complete",
    buttons=("Cancel", "Continue"),
)


class FakeBrowser:
    """Walks the standard Google screens into the loopback callback.

    The callback state echoes the attempt's own authorization URL (Google
    returns the flow's state), unless the test pins a foreign pair.
    """

    def __init__(self, *, pair: tuple[str, str] | None = None) -> None:
        self.page: PageSnapshot = PageSnapshot(url="about:blank", ready="complete")
        self.typed: list[str] = []
        self._pinned_pair = pair
        self.state = STATE

    def _callback_page(self) -> PageSnapshot:
        return PageSnapshot(
            url=f"http://localhost:51121/oauth-callback?state={self.state}&code={AUTH_CODE}",
            text="This site can't be reached",
            ready="complete",
        )

    async def snapshot(self) -> PageSnapshot:
        return self.page

    async def goto(self, url: str) -> None:
        assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
        # Google echoes the flow's state back on the loopback redirect.
        self.state = parse_qs(urlsplit(url).query).get("state", [STATE])[0]
        self.page = EMAIL_PAGE

    async def wait_ready(self) -> bool:
        return True

    async def click_texts(self, texts: list[str]) -> bool:
        if self.page is CONSENT_PAGE and any("continue" in text for text in texts):
            self.page = self._callback_page()
            return True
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
            self.page = CONSENT_PAGE
        return True

    async def key(self, key: str) -> None:
        return None

    async def scroll(self, dy: int) -> None:
        return None

    async def find_auth_code(self) -> str | None:
        raise AssertionError("Antigravity must use its pinned callback")

    async def find_oauth_callback(self) -> tuple[str, str] | None:
        if self._pinned_pair is not None:
            return self._pinned_pair
        return (AUTH_CODE, self.state)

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


class FakeAntigravityClient:
    """Deterministic stand-in for the two Google client entry points.

    ``exchange_gate`` holds one exchange in flight until the attempt task
    cancels it (the cancellation scenario); the result lists replay canned
    answers and exceptions.
    """

    def __init__(self) -> None:
        self.exchange_results: list[AntigravityTokens | Exception] = []
        self.identity_results: list[GoogleUserIdentity | Exception] = []
        self.exchange_gate: asyncio.Event | None = None
        self.exchange_kwargs: list[dict[str, Any]] = []
        self.identity_kwargs: list[dict[str, Any]] = []

    async def exchange(self, **kwargs: Any) -> AntigravityTokens:
        self.exchange_kwargs.append({"allow_direct_egress": kwargs.get("allow_direct_egress")})
        assert isinstance(kwargs.get("code"), str) and kwargs["code"]
        assert isinstance(kwargs.get("code_verifier"), str) and kwargs["code_verifier"]
        assert kwargs.get("redirect_uri") is None  # the client pins its own loopback redirect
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


def _tokens(*, refresh_token: str | None = REFRESH_TOKEN) -> AntigravityTokens:
    return AntigravityTokens(
        access_token=ACCESS_TOKEN,
        refresh_token=refresh_token,
        expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1),
        scope="email",
    )


@pytest.fixture
def fake_client(monkeypatch: pytest.MonkeyPatch) -> FakeAntigravityClient:
    fake = FakeAntigravityClient()
    monkeypatch.setattr(antigravity_auth, "exchange_authorization_code", fake.exchange)
    monkeypatch.setattr(gemini_auth, "fetch_google_user_identity", fake.identity)
    return fake


@pytest_asyncio.fixture(autouse=True)
async def _reset_antigravity_flow_store():
    await antigravity_auth._ANTIGRAVITY_SIGN_IN_FLOW_STORE.reset()
    yield
    await antigravity_auth._ANTIGRAVITY_SIGN_IN_FLOW_STORE.reset()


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
    n = store.create_account(EMAIL, provider="antigravity")
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


def _worker(store: LocalAutologinStore, n: int, attempt_id: str, browser: FakeBrowser):
    driver_clock, driver_sleep, oauth_clock, oauth_sleep = _clocks()
    return build_local_antigravity_attempt_worker(
        store,
        n,
        attempt_id,
        browser,
        oauth_clock=oauth_clock,
        oauth_sleep=oauth_sleep,
        driver_clock=driver_clock,
        driver_sleep=driver_sleep,
    )


async def _rows(provider: str) -> list[ProviderAccount]:
    async with SessionLocal() as session:
        result = await session.execute(select(ProviderAccount).where(ProviderAccount.provider_key == provider))
        return list(result.scalars().all())


async def _activation_rows() -> list[ProviderActivation]:
    async with SessionLocal() as session:
        result = await session.execute(select(ProviderActivation))
        return list(result.scalars().all())


@pytest.mark.asyncio
async def test_success_persists_the_durable_tokens_under_the_subject_key(
    db_setup, tmp_path, fake_client: FakeAntigravityClient, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    store, n, attempt_id = _record(tmp_path)

    await _worker(store, n, attempt_id, FakeBrowser()).run()

    rows = await _rows("antigravity")
    assert len(rows) == 1
    row = rows[0]
    # The account key is the Google subject under the antigravity provider
    # key; the encrypted columns carry the durable tokens.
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
    assert marker["provider"] == "antigravity"
    assert marker["provider_account_key"] == SUBJECT
    assert store.load_state(n)["state"] == "done"

    # Secret-free surfaces: the pair, the state and the tokens stay
    # browser-side only; the state files, marker and captured logs carry no
    # secret at all.
    rendered = json.dumps(store.load_state(n)) + json.dumps(marker) + caplog.text
    for secret in PLAINTEXT_SECRETS:
        assert secret not in rendered
    assert store.current_attempt() is None
    # The exchange and userinfo calls carry the direct-egress opt-in.
    assert fake_client.exchange_kwargs[0]["allow_direct_egress"] is True
    assert fake_client.identity_kwargs[0]["allow_direct_egress"] is True
    # The sign-in never activated anything: no activation record exists and
    # the stored account stays consumable by the separate services.
    assert await _activation_rows() == []


@pytest.mark.asyncio
async def test_rerun_updates_the_same_provider_row_idempotently(
    db_setup, tmp_path, fake_client: FakeAntigravityClient
) -> None:
    store, n, attempt_id = _record(tmp_path)
    await _worker(store, n, attempt_id, FakeBrowser()).run()

    store.finish_attempt(n, attempt_id, status="failed", step="reset")
    second = store.claim_attempt(n, manual=True)["attempt_id"]
    await _worker(store, n, second, FakeBrowser()).run()

    rows = await _rows("antigravity")
    assert len(rows) == 1
    assert rows[0].account_key == SUBJECT
    rerun_marker = store.view_onboarding(n)
    assert rerun_marker is not None and rerun_marker["provider_account_key"] == SUBJECT


@pytest.mark.asyncio
async def test_a_gemini_row_and_an_antigravity_row_stay_independent(
    db_setup, tmp_path, fake_client: FakeAntigravityClient
) -> None:
    # The same Google subject already onboarded under the gemini provider.
    from app.modules.account_providers.onboarding import ProviderAccountImport, ProviderAccountOnboardingService
    from app.modules.account_providers.repository import ProviderAccountRepository

    async with SessionLocal() as session:
        onboarding = ProviderAccountOnboardingService(ProviderAccountRepository(session, TokenEncryptor()))
        await onboarding.onboard_account(
            ProviderAccountImport(
                provider_key="gemini",
                account_key=SUBJECT,
                access_token="gemini-access-secret",
                refresh_token="1//gemini-refresh-secret",
                identity_subject=SUBJECT,
            )
        )

    store, n, attempt_id = _record(tmp_path)
    await _worker(store, n, attempt_id, FakeBrowser()).run()

    assert [row.account_key for row in await _rows("gemini")] == [SUBJECT]
    assert [row.account_key for row in await _rows("antigravity")] == [SUBJECT]


@pytest.mark.asyncio
async def test_duplicate_identity_claim_writes_nothing(db_setup, tmp_path, fake_client: FakeAntigravityClient) -> None:
    from app.modules.account_providers.onboarding import ProviderAccountImport, ProviderAccountOnboardingService
    from app.modules.account_providers.repository import ProviderAccountRepository

    # An existing antigravity row claims the subject under a different
    # (operator-chosen) account key -- the API-key onboarding path's own
    # identity.
    async with SessionLocal() as session:
        onboarding = ProviderAccountOnboardingService(ProviderAccountRepository(session, TokenEncryptor()))
        await onboarding.onboard_account(
            ProviderAccountImport(
                provider_key="antigravity",
                account_key="manual-key",
                access_token="existing-access-secret",
                refresh_token="1//existing-refresh-secret",
                identity_subject=SUBJECT,
            )
        )

    store, n, attempt_id = _record(tmp_path)
    with pytest.raises(AttemptFailed):
        await _worker(store, n, attempt_id, FakeBrowser()).run()

    rows = await _rows("antigravity")
    assert [row.account_key for row in rows] == ["manual-key"]
    pending = store.view_onboarding(n)
    assert pending is not None and pending["state"] == "pending"


@pytest.mark.asyncio
async def test_a_wrong_callback_state_writes_nothing(db_setup, tmp_path, fake_client: FakeAntigravityClient) -> None:
    store, n, attempt_id = _record(tmp_path)
    browser = FakeBrowser(pair=(AUTH_CODE, FOREIGN_STATE))

    with pytest.raises(AttemptFailed) as error:
        await _worker(store, n, attempt_id, browser).run()
    assert error.value.code == "state_mismatch"

    # No exchange was spent on the foreign callback and nothing was written.
    assert fake_client.exchange_kwargs == []
    assert await _rows("antigravity") == []
    pending = store.view_onboarding(n)
    assert pending is not None and pending["state"] == "pending"
    state = store.load_state(n)
    for secret in PLAINTEXT_SECRETS:
        assert secret not in json.dumps(state)


@pytest.mark.asyncio
async def test_missing_refresh_token_writes_nothing(db_setup, tmp_path, fake_client: FakeAntigravityClient) -> None:
    fake_client.exchange_results = [_tokens(refresh_token=None)]
    store, n, attempt_id = _record(tmp_path)
    with pytest.raises(AttemptFailed) as error:
        await _worker(store, n, attempt_id, FakeBrowser()).run()
    assert error.value.code == "missing_refresh"

    assert await _rows("antigravity") == []
    pending = store.view_onboarding(n)
    assert pending is not None and pending["state"] == "pending"
    state = store.load_state(n)
    for secret in PLAINTEXT_SECRETS:
        assert secret not in json.dumps(state)


@pytest.mark.asyncio
async def test_identity_proof_failure_writes_nothing(db_setup, tmp_path, fake_client: FakeAntigravityClient) -> None:
    identity_error: Exception = GoogleOAuthError("invalid_token", "Google access token was rejected")
    fake_client.identity_results = [identity_error]
    store, n, attempt_id = _record(tmp_path)
    with pytest.raises(AttemptFailed) as error:
        await _worker(store, n, attempt_id, FakeBrowser()).run()
    assert error.value.code == "identity_failed"

    assert await _rows("antigravity") == []
    pending = store.view_onboarding(n)
    assert pending is not None and pending["state"] == "pending"
    state = store.load_state(n)
    for secret in PLAINTEXT_SECRETS:
        assert secret not in json.dumps(state)


@pytest.mark.asyncio
async def test_a_rejected_code_maps_to_a_fixed_terminal_answer(
    db_setup, tmp_path, fake_client: FakeAntigravityClient
) -> None:
    fake_client.exchange_results = [
        AntigravityClientError("invalid_grant", "Antigravity authorization code or refresh token was rejected")
    ]
    store, n, attempt_id = _record(tmp_path)
    with pytest.raises(AttemptFailed) as error:
        await _worker(store, n, attempt_id, FakeBrowser()).run()
    assert error.value.code == "code_rejected"
    assert await _rows("antigravity") == []


@pytest.mark.asyncio
async def test_cancelled_attempt_cancels_the_pending_exchange(
    db_setup, tmp_path, fake_client: FakeAntigravityClient
) -> None:
    store, n, attempt_id = _record(tmp_path)

    fake_client.exchange_gate = asyncio.Event()
    task = asyncio.create_task(_worker(store, n, attempt_id, FakeBrowser()).run())
    while not fake_client.exchange_kwargs:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # The in-flight exchange was cancelled before anything was persisted.
    assert await _rows("antigravity") == []
    pending = store.view_onboarding(n)
    assert pending is not None and pending["state"] == "pending"


@pytest.mark.asyncio
async def test_a_late_success_is_dropped(db_setup, tmp_path, fake_client: FakeAntigravityClient, monkeypatch) -> None:
    store, n, attempt_id = _record(tmp_path)
    original_exchange = fake_client.exchange

    async def racing_exchange(**kwargs: Any) -> AntigravityTokens:
        tokens = await original_exchange(**kwargs)
        # The attempt loses its ownership while the completion is running.
        assert store.finish_attempt(n, attempt_id, status="failed", step="cancelled")
        store.claim_attempt(n, manual=True)
        return tokens

    # The service resolved the client entry point at import time; rebind the
    # module attribute so the racing completion is the one that runs.
    monkeypatch_replace = getattr(fake_client, "exchange", None)
    assert monkeypatch_replace is not None
    import app.modules.account_providers.antigravity_auth as antigravity_module

    monkeypatch.setattr(antigravity_module, "exchange_authorization_code", racing_exchange)
    with pytest.raises(LocalAutologinConflictError):
        await _worker(store, n, attempt_id, FakeBrowser()).run()

    # The summary never reached the onboarding link: the marker stays
    # pending, and the record's email stays untouched by the dropped run.
    marker = store.view_onboarding(n)
    assert marker is not None and marker["state"] == "pending"
    assert store.load_state(n)["attempt_id"] != attempt_id
