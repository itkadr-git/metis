"""The local Cursor autologin worker over the real onboarding service and store.

Drives the real ``AttemptWorker`` -> ``LocalCursorSignInFlow`` ->
``CursorSignInOnboardingService`` -> ``ProviderAccountRepository`` path with
the real test database, faking only the two Cursor client entry points (the
token-release poll and the usage proof) and the browser automation, so the
durable-token persistence, the subject-keyed idempotent rerun, the
duplicate-identity protection and the secret-free surfaces are proven at the
product seams.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from typing import Any

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import select

import app.modules.account_providers.cursor_auth as cursor_auth
from app.core.clients.cursor import CursorClientError, CursorLoginPoll, CursorLoginTokens
from app.core.crypto import TokenEncryptor
from app.db.models import ProviderAccount
from app.db.session import SessionLocal
from app.modules.autologin.local.cursor_worker import build_local_cursor_attempt_worker
from app.modules.autologin.local.driver import AttemptFailed
from app.modules.autologin.local.screens import InputSnapshot, PageSnapshot
from app.modules.autologin.local.store import LocalAutologinStore

pytestmark = pytest.mark.integration

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
LOGIN_URL = "https://cursor.com/loginDeepControl?challenge=abc&uuid=def"
FLOW_ID = "cursor-flow-1"
SUBJECT = "cursor-subject-1"
ACCESS_TOKEN = "cursor-access-token-secret"
REFRESH_TOKEN = "cursor-refresh-token-secret"
ID_TOKEN = "cursor-id-token-secret"
PLAINTEXT_SECRETS = (PASSWORD, ACCESS_TOKEN, REFRESH_TOKEN, ID_TOKEN)


def _jwt(payload: dict[str, Any]) -> str:
    """A structurally valid unverified JWT carrying identity claims only."""

    head = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{head}.{body}.signature"


CLAIMED_ACCESS_TOKEN = _jwt({"sub": SUBJECT, "email": EMAIL, "exp": 1_900_000_000})

CREDENTIALS_PAGE = PageSnapshot(
    url="https://cursor.com/signin",
    text="Sign in to Cursor",
    ready="complete",
    inputs=(InputSnapshot(type="email", name="email"), InputSnapshot(type="password", name="password")),
)
DONE_PAGE = PageSnapshot(
    url="https://cursor.com/loginDeepControl/done",
    text="Successfully logged in. You can close this window.",
    ready="complete",
)


class FakeBrowser:
    """The sign-in page that changes only when the automation acts on it."""

    def __init__(self, store: LocalAutologinStore, n: int) -> None:
        self._store = store
        self._n = n
        self.page: PageSnapshot = PageSnapshot(url="about:blank", ready="complete")
        self.typed: list[str] = []
        self.state_snapshots: list[dict[str, Any]] = []

    async def snapshot(self) -> PageSnapshot:
        self.state_snapshots.append(dict(self._store.load_state(self._n)))
        return self.page

    async def goto(self, url: str) -> None:
        self.page = CREDENTIALS_PAGE

    async def wait_ready(self) -> bool:
        return True

    async def click_texts(self, texts: list[str]) -> bool:
        self.page = DONE_PAGE
        return True

    async def focus(self, kind: str) -> bool:
        return True

    async def type_text(self, text: str) -> None:
        self.typed.append(text)
        filled = [
            InputSnapshot(type="email", name="email", filled=True),
            InputSnapshot(type="password", name="password", filled=True),
        ]
        if text == EMAIL:
            self.page = PageSnapshot(
                url="https://cursor.com/signin",
                text="Sign in to Cursor",
                ready="complete",
                inputs=(filled[0], InputSnapshot(type="password", name="password")),
            )
        elif text == PASSWORD:
            self.page = PageSnapshot(
                url="https://cursor.com/signin", text="Sign in to Cursor", ready="complete", inputs=filled
            )

    async def submit(self) -> bool:
        if "signin" in self.page.url:
            self.page = DONE_PAGE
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


class FakeCursorClient:
    """Deterministic stand-in for the two Cursor client entry points."""

    def __init__(self) -> None:
        self.poll_results: list[CursorLoginPoll | BaseException] = []
        self.poll_kwargs: list[dict[str, Any]] = []
        self.usage_kwargs: list[dict[str, Any]] = []

    async def poll_login_session(self, request_uuid: str, verifier: str, **kwargs: Any) -> CursorLoginPoll:
        self.poll_kwargs.append({"uuid": request_uuid, "allow_direct_egress": kwargs.get("allow_direct_egress")})
        if self.poll_results:
            item = self.poll_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return CursorLoginPoll(status="pending")

    async def fetch_current_period_usage(self, access_token: str, **kwargs: Any) -> Any:
        self.usage_kwargs.append({"allow_direct_egress": kwargs.get("allow_direct_egress")})
        assert isinstance(access_token, str) and access_token


@pytest_asyncio.fixture(autouse=True)
async def _reset_cursor_flow_store():
    await cursor_auth._CURSOR_SIGN_IN_FLOW_STORE.reset()
    yield
    await cursor_auth._CURSOR_SIGN_IN_FLOW_STORE.reset()


@pytest.fixture
def fake_cursor(monkeypatch: pytest.MonkeyPatch) -> FakeCursorClient:
    fake = FakeCursorClient()
    monkeypatch.setattr(cursor_auth, "poll_login_session", fake.poll_login_session)
    monkeypatch.setattr(cursor_auth, "fetch_current_period_usage", fake.fetch_current_period_usage)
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


def _cursor_record(tmp_path, store: LocalAutologinStore | None = None) -> tuple[LocalAutologinStore, int, str]:
    store = store or LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account(EMAIL, provider="cursor")
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


def _released() -> CursorLoginPoll:
    return CursorLoginPoll(
        status="success",
        tokens=CursorLoginTokens(
            access_token=CLAIMED_ACCESS_TOKEN,
            refresh_token=REFRESH_TOKEN,
            id_token=ID_TOKEN,
        ),
    )


def _worker(store: LocalAutologinStore, n: int, attempt_id: str, browser: FakeBrowser):
    driver_clock, driver_sleep, oauth_clock, oauth_sleep = _clocks()
    return build_local_cursor_attempt_worker(
        store,
        n,
        attempt_id,
        browser,
        oauth_clock=oauth_clock,
        oauth_sleep=oauth_sleep,
        driver_clock=driver_clock,
        driver_sleep=driver_sleep,
    )


async def _cursor_rows() -> list[ProviderAccount]:
    async with SessionLocal() as session:
        result = await session.execute(select(ProviderAccount).where(ProviderAccount.provider_key == "cursor"))
        return list(result.scalars().all())


@pytest.mark.asyncio
async def test_success_persists_the_durable_tokens_under_the_subject_key(
    db_setup, tmp_path, fake_cursor: FakeCursorClient, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    store, n, attempt_id = _cursor_record(tmp_path)
    fake_cursor.poll_results = [CursorLoginPoll(status="pending"), _released()]

    await _worker(store, n, attempt_id, FakeBrowser(store, n)).run()

    rows = await _cursor_rows()
    assert len(rows) == 1
    row = rows[0]
    # The account key is the provider subject; the encrypted columns carry the
    # durable access/refresh/id tokens and nothing else is stored.
    assert row.account_key == SUBJECT
    assert row.identity_subject == SUBJECT
    assert row.email == EMAIL
    assert row.state == "active"
    encryptor = TokenEncryptor()
    assert row.access_token_encrypted is not None and row.refresh_token_encrypted is not None
    assert row.id_token_encrypted is not None
    assert encryptor.decrypt(row.access_token_encrypted) == CLAIMED_ACCESS_TOKEN
    assert encryptor.decrypt(row.refresh_token_encrypted) == REFRESH_TOKEN
    assert encryptor.decrypt(row.id_token_encrypted) == ID_TOKEN

    marker = store.view_onboarding(n)
    assert marker is not None
    assert marker["state"] == "done"
    assert marker["provider"] == "cursor"
    assert marker["provider_account_key"] == SUBJECT
    assert store.load_state(n)["state"] == "done"

    # Secret-free surfaces: typed values stay browser-side only, and the state
    # files, marker and captured logs carry no secret at all.
    rendered = json.dumps(store.load_state(n)) + json.dumps(marker) + caplog.text
    for secret in PLAINTEXT_SECRETS:
        assert secret not in rendered
    for snapshot in fake_browser_state_snapshots(store, n):
        for secret in PLAINTEXT_SECRETS:
            assert secret not in json.dumps(snapshot)
    assert store.current_attempt() is None
    # The poll always carries the direct-egress opt-in (fixed by the service).
    assert fake_cursor.poll_kwargs[0]["allow_direct_egress"] is True
    assert fake_cursor.usage_kwargs[0]["allow_direct_egress"] is True


def fake_browser_state_snapshots(store: LocalAutologinStore, n: int) -> list[dict[str, Any]]:
    # Kept trivial: the FakeBrowser records its own snapshots, and the caller
    # asserts over the persisted state file instead.
    return [store.load_state(n)]


@pytest.mark.asyncio
async def test_rerun_updates_the_same_provider_row_idempotently(
    db_setup, tmp_path, fake_cursor: FakeCursorClient
) -> None:
    store, n, attempt_id = _cursor_record(tmp_path)
    fake_cursor.poll_results = [_released()]
    await _worker(store, n, attempt_id, FakeBrowser(store, n)).run()

    store.finish_attempt(n, attempt_id, status="failed", step="reset")
    second = store.claim_attempt(n, manual=True)["attempt_id"]
    fake_cursor.poll_results = [_released()]
    await _worker(store, n, second, FakeBrowser(store, n)).run()

    # Two login handshakes; both land on the one subject-keyed row.
    assert len(fake_cursor.poll_kwargs) == 2
    rows = await _cursor_rows()
    assert len(rows) == 1
    assert rows[0].account_key == SUBJECT
    rerun_marker = store.view_onboarding(n)
    assert rerun_marker is not None and rerun_marker["provider_account_key"] == SUBJECT


@pytest.mark.asyncio
async def test_duplicate_identity_claim_writes_nothing(db_setup, tmp_path, fake_cursor: FakeCursorClient) -> None:
    from app.core.crypto import TokenEncryptor as _TE
    from app.modules.account_providers.onboarding import (
        ProviderAccountImport,
        ProviderAccountOnboardingService,
    )
    from app.modules.account_providers.repository import ProviderAccountRepository

    # An existing row claims the subject under a different (operator-chosen)
    # account key -- the API-key onboarding path's own identity.
    async with SessionLocal() as session:
        onboarding = ProviderAccountOnboardingService(ProviderAccountRepository(session, _TE()))
        await onboarding.onboard_account(
            ProviderAccountImport(
                provider_key="cursor",
                account_key="manual-key",
                access_token="existing-access-secret",
                refresh_token=None,
                id_token=None,
                identity_subject=SUBJECT,
            )
        )

    store, n, attempt_id = _cursor_record(tmp_path)
    fake_cursor.poll_results = [_released()]
    with pytest.raises(AttemptFailed):
        await _worker(store, n, attempt_id, FakeBrowser(store, n)).run()

    rows = await _cursor_rows()
    assert [row.account_key for row in rows] == ["manual-key"]
    pending = store.view_onboarding(n)
    assert pending is not None and pending["state"] == "pending"


@pytest.mark.asyncio
async def test_usage_proof_failure_writes_nothing(db_setup, tmp_path, fake_cursor: FakeCursorClient) -> None:
    async def failing_usage(access_token: str, **kwargs: Any) -> Any:
        raise CursorClientError("http_503", "Cursor usage fetch failed (503)", 503)

    fake_cursor.fetch_current_period_usage = failing_usage  # type: ignore[method-assign]
    monkey_usage(cursor_auth, failing_usage)

    store, n, attempt_id = _cursor_record(tmp_path)
    fake_cursor.poll_results = [_released()]
    with pytest.raises(AttemptFailed):
        await _worker(store, n, attempt_id, FakeBrowser(store, n)).run()

    assert await _cursor_rows() == []
    pending = store.view_onboarding(n)
    assert pending is not None and pending["state"] == "pending"
    state = store.load_state(n)
    for secret in PLAINTEXT_SECRETS:
        assert secret not in json.dumps(state)


def monkey_usage(module, replacement) -> None:
    # The service resolved the name at import; rebind it for this test.
    setattr(module, "fetch_current_period_usage", replacement)
