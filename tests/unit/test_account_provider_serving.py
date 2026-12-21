"""Serving-pool selection and conditional reauth behavior on a real database.

Every test runs against a throwaway file-backed SQLite database built through
``Base.metadata.create_all`` -- real SQL against the real ``provider_accounts``
schema, isolated per test, with the clock injected so cooldown expiry and
fairness are driven without sleeps. Plaintext tokens exist only as call
arguments and inside the single selected lease.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.crypto import TokenEncryptor
from app.core.utils.time import utcnow
from app.db.models import Base, ProviderAccount
from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.descriptors import (
    ANTIGRAVITY_PROVIDER,
    CURSOR_PROVIDER,
    GEMINI_PROVIDER,
    GITHUB_COPILOT_PROVIDER,
    GROK_PROVIDER,
    ProviderDescriptor,
)
from app.modules.account_providers.errors import AccountProviderError, UnknownProviderError
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ProviderServingPool, ServingFailureKind
from app.modules.account_providers.states import ProviderAccountState

pytestmark = pytest.mark.unit

ACCESS = "access-plain-serving"
REFRESH = "refresh-plain-serving"
ID_TOKEN = "id-plain-serving"
CIPHERTEXT_MARK = "gAAAA"


class _FakeClock:
    """Hand-advanced monotonic clock; ``advance`` stands in for sleeps."""

    def __init__(self, start: float = 1000.0) -> None:
        self._monotonic = start

    def monotonic(self) -> float:
        return self._monotonic

    def time(self) -> float:
        return self._monotonic

    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=self._monotonic - 1000.0)

    def advance(self, seconds: float) -> None:
        self._monotonic += seconds


def _snapshot(
    provider: ProviderDescriptor,
    account_key: str,
    state: ProviderAccountState = ProviderAccountState.ACTIVE,
) -> ProviderAccountSnapshot:
    return ProviderAccountSnapshot(provider=provider, account_key=account_key, state=state)


@pytest.fixture
async def session_factory(tmp_path: Path) -> AsyncIterator[Callable[[], AsyncSession]]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'provider-serving.sqlite3'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    maker = async_sessionmaker(engine, expire_on_commit=False)

    def get_session() -> AsyncSession:
        return maker()

    yield get_session

    await engine.dispose()


@pytest.fixture
def encryptor() -> TokenEncryptor:
    return TokenEncryptor(key=Fernet.generate_key())


@pytest.fixture
def clock() -> _FakeClock:
    return _FakeClock()


def _pool(
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    clock: _FakeClock,
    *,
    base: timedelta = timedelta(seconds=30.0),
    maximum: timedelta = timedelta(minutes=10.0),
) -> ProviderServingPool:
    return ProviderServingPool(
        session_factory,
        encryptor,
        clock=clock,
        base_cooldown=base,
        max_cooldown=maximum,
    )


async def _seed(
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    provider: ProviderDescriptor,
    account_key: str,
    state: ProviderAccountState = ProviderAccountState.ACTIVE,
    *,
    access: str = ACCESS,
    last_refresh: datetime | None = None,
    access_expires_at: datetime | None = None,
    provider_project_id: str | None = None,
) -> None:
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        await repo.upsert(
            _snapshot(provider, account_key, state),
            access_token=access,
            refresh_token=REFRESH,
            id_token=ID_TOKEN,
            last_refresh=last_refresh,
            access_expires_at=access_expires_at,
            provider_project_id=provider_project_id,
        )


async def _state_of(
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    provider: ProviderDescriptor,
    account_key: str,
) -> ProviderAccountState:
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        row = await repo.get(provider.key, account_key)
        assert row is not None
        return repo.to_snapshot(row).state


async def _stored_ciphertext(
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    provider: ProviderDescriptor,
    account_key: str,
) -> bytes:
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        row = await repo.get(provider.key, account_key)
        assert row is not None
        return row.access_token_encrypted


@pytest.mark.asyncio
async def test_lease_carries_serving_metadata_without_rendering_it(
    session_factory, encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    expires_at = datetime(2027, 2, 3, 4, 5, 6)
    await _seed(
        session_factory,
        encryptor,
        GROK_PROVIDER,
        "with-metadata",
        access_expires_at=expires_at,
        provider_project_id="project-internal",
    )

    lease = await _pool(session_factory, encryptor, clock).acquire(GROK_PROVIDER)

    assert lease is not None
    assert lease.access_expires_at == expires_at
    assert lease.provider_project_id == "project-internal"
    rendered = repr(lease)
    assert "project-internal" not in rendered
    assert "2027-02-03" not in rendered


async def test_acquire_serves_only_active_accounts(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    for key, state in (
        ("k-banned", ProviderAccountState.BANNED),
        ("k-active", ProviderAccountState.ACTIVE),
        ("k-paused", ProviderAccountState.PAUSED),
        ("k-reauth", ProviderAccountState.REAUTH_REQUIRED),
        ("k-retired", ProviderAccountState.RETIRED),
    ):
        await _seed(session_factory, encryptor, GEMINI_PROVIDER, key, state)
    pool = _pool(session_factory, encryptor, clock)

    lease = await pool.acquire(GEMINI_PROVIDER)
    assert lease is not None
    assert lease.identity == (GEMINI_PROVIDER.key.value, "k-active")
    # Without a failure report the account stays eligible; a second acquire repeats it.
    again = await pool.acquire(GEMINI_PROVIDER)
    assert again is not None
    assert again.identity == lease.identity

    assert await pool.acquire(GROK_PROVIDER) is None


@pytest.mark.asyncio
async def test_unknown_provider_is_refused(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    pool = _pool(session_factory, encryptor, clock)
    with pytest.raises(UnknownProviderError):
        await pool.acquire("no_such_provider")
    with pytest.raises(UnknownProviderError):
        pool.cooldown_remaining("no_such_provider", "k-1")


@pytest.mark.asyncio
async def test_pool_bounds_are_validated(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    with pytest.raises(ValueError):
        ProviderServingPool(session_factory, encryptor, clock=clock, base_cooldown=timedelta(0))
    with pytest.raises(ValueError):
        ProviderServingPool(
            session_factory,
            encryptor,
            clock=clock,
            base_cooldown=timedelta(minutes=5),
            max_cooldown=timedelta(minutes=1),
        )
    with pytest.raises(ValueError):
        ProviderServingPool(session_factory, encryptor, clock=clock, backoff=0.5)


@pytest.mark.asyncio
async def test_acquire_rotates_fairly_and_deterministically(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    for key in ("k1", "k2", "k3"):
        await _seed(session_factory, encryptor, GROK_PROVIDER, key)
    pool = _pool(session_factory, encryptor, clock)

    served = []
    for _ in range(6):
        lease = await pool.acquire(GROK_PROVIDER)
        assert lease is not None
        served.append(lease.account_key)
    assert served == ["k1", "k2", "k3", "k1", "k2", "k3"]

    # A fresh replica-local instance over the same store restarts the same order.
    fresh = _pool(session_factory, encryptor, clock)
    fresh_served = []
    for _ in range(3):
        lease = await fresh.acquire(GROK_PROVIDER)
        assert lease is not None
        fresh_served.append(lease.account_key)
    assert fresh_served == ["k1", "k2", "k3"]


@pytest.mark.asyncio
async def test_cooldown_skips_account_until_expiry(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1")
    pool = _pool(session_factory, encryptor, clock)

    lease = await pool.acquire(GEMINI_PROVIDER)
    assert lease is not None
    applied = pool.report_failure(lease, ServingFailureKind.TRANSIENT)
    assert applied == timedelta(seconds=30.0)
    assert pool.cooldown_remaining(GEMINI_PROVIDER, "k1") == timedelta(seconds=30.0)
    assert await pool.acquire(GEMINI_PROVIDER) is None

    clock.advance(29.0)
    assert pool.cooldown_remaining(GEMINI_PROVIDER, "k1") == timedelta(seconds=1.0)
    assert await pool.acquire(GEMINI_PROVIDER) is None

    clock.advance(1.0)
    assert pool.cooldown_remaining(GEMINI_PROVIDER, "k1") == timedelta(0)
    recovered = await pool.acquire(GEMINI_PROVIDER)
    assert recovered is not None
    assert recovered.identity == lease.identity


@pytest.mark.asyncio
async def test_failure_kinds_weight_the_first_cooldown(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k-rate")
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k-quota")
    pool = _pool(session_factory, encryptor, clock)

    rate_lease = await pool.acquire(GEMINI_PROVIDER)
    assert rate_lease is not None
    assert pool.report_failure(rate_lease, ServingFailureKind.RATE_LIMITED) == timedelta(seconds=60.0)
    quota_lease = await pool.acquire(GEMINI_PROVIDER)
    assert quota_lease is not None
    assert pool.report_failure(quota_lease, ServingFailureKind.QUOTA_EXHAUSTED) == timedelta(seconds=120.0)


@pytest.mark.asyncio
async def test_backoff_grows_and_stays_bounded(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1")
    pool = _pool(session_factory, encryptor, clock, base=timedelta(seconds=30.0), maximum=timedelta(seconds=100.0))

    for expected in (30.0, 60.0, 100.0, 100.0):
        lease = await pool.acquire(GEMINI_PROVIDER)
        assert lease is not None
        assert pool.report_failure(lease, ServingFailureKind.TRANSIENT) == timedelta(seconds=expected)
        assert pool.cooldown_remaining(GEMINI_PROVIDER, "k1") == timedelta(seconds=expected)
        clock.advance(expected)


@pytest.mark.asyncio
async def test_success_clears_cooldown_and_resets_backoff(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1")
    pool = _pool(session_factory, encryptor, clock)

    lease = await pool.acquire(GEMINI_PROVIDER)
    assert lease is not None
    pool.report_failure(lease, ServingFailureKind.TRANSIENT)
    pool.report_success(lease)
    assert pool.cooldown_remaining(GEMINI_PROVIDER, "k1") == timedelta(0)
    served = await pool.acquire(GEMINI_PROVIDER)
    assert served is not None

    # The failure streak was reset: the next failure starts at the base delay again.
    assert pool.report_failure(served, ServingFailureKind.TRANSIENT) == timedelta(seconds=30.0)


@pytest.mark.asyncio
async def test_release_never_penalizes(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1")
    pool = _pool(session_factory, encryptor, clock)

    lease = await pool.acquire(GEMINI_PROVIDER)
    assert lease is not None
    pool.release(lease)
    assert pool.cooldown_remaining(GEMINI_PROVIDER, "k1") == timedelta(0)
    again = await pool.acquire(GEMINI_PROVIDER)
    assert again is not None
    assert await _state_of(session_factory, encryptor, GEMINI_PROVIDER, "k1") is ProviderAccountState.ACTIVE


@pytest.mark.asyncio
async def test_cooldown_and_rotation_are_isolated_per_provider(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1")
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k2")
    await _seed(session_factory, encryptor, GROK_PROVIDER, "k1")
    await _seed(session_factory, encryptor, GROK_PROVIDER, "k2")
    pool = _pool(session_factory, encryptor, clock)

    gemini_lease = await pool.acquire(GEMINI_PROVIDER)
    assert gemini_lease is not None
    assert gemini_lease.identity == (GEMINI_PROVIDER.key.value, "k1")
    pool.report_failure(gemini_lease, ServingFailureKind.TRANSIENT)

    next_gemini = await pool.acquire(GEMINI_PROVIDER)
    assert next_gemini is not None
    assert next_gemini.account_key == "k2"

    # The same account key stays fully usable on the other provider.
    grok_lease = await pool.acquire(GROK_PROVIDER)
    assert grok_lease is not None
    assert grok_lease.identity == (GROK_PROVIDER.key.value, "k1")
    assert pool.cooldown_remaining(GROK_PROVIDER, "k1") == timedelta(0)
    next_grok = await pool.acquire(GROK_PROVIDER)
    assert next_grok is not None
    assert next_grok.account_key == "k2"


@pytest.mark.asyncio
async def test_auth_rejection_moves_active_account_to_reauth_required(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1")
    pool = _pool(session_factory, encryptor, clock)

    lease = await pool.acquire(GEMINI_PROVIDER)
    assert lease is not None
    assert await pool.report_auth_rejected(lease) is True
    assert await _state_of(session_factory, encryptor, GEMINI_PROVIDER, "k1") is ProviderAccountState.REAUTH_REQUIRED
    assert await pool.acquire(GEMINI_PROVIDER) is None


@pytest.mark.asyncio
async def test_auth_rejection_after_reimport_leaves_the_fresher_record_alone(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1", access="access-v1")
    pool = _pool(session_factory, encryptor, clock)

    stale_lease = await pool.acquire(GEMINI_PROVIDER)
    assert stale_lease is not None

    # A reimport rotates the credentials under the same identity while the stale lease is out.
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1", access="access-v2")

    assert await pool.report_auth_rejected(stale_lease) is False
    assert await _state_of(session_factory, encryptor, GEMINI_PROVIDER, "k1") is ProviderAccountState.ACTIVE

    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        row = await repo.get(GEMINI_PROVIDER.key, "k1")
        assert row is not None
        assert repo.decrypt_credentials(row).access_token == "access-v2"

    fresh_lease = await pool.acquire(GEMINI_PROVIDER)
    assert fresh_lease is not None
    assert await pool.report_auth_rejected(fresh_lease) is True


@pytest.mark.asyncio
async def test_conditional_write_rejects_wrong_ciphertext_and_missing_rows(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1")
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)

        wrong = await repo.mark_reauth_required_if_unchanged(
            GEMINI_PROVIDER.key,
            "k1",
            expected_access_token_encrypted=encryptor.encrypt("other-access"),
        )
        assert wrong is False
        row = await repo.get(GEMINI_PROVIDER.key, "k1")
        assert row is not None
        assert repo.to_snapshot(row).state is ProviderAccountState.ACTIVE

        assert (
            await repo.mark_reauth_required_if_unchanged(
                GEMINI_PROVIDER.key,
                "missing",
                expected_access_token_encrypted=b"gAAAA-nothing",
            )
            is False
        )

        with pytest.raises(UnknownProviderError):
            await repo.mark_reauth_required_if_unchanged(
                "no_such_provider",
                "k1",
                expected_access_token_encrypted=b"gAAAA-nothing",
            )


@pytest.mark.asyncio
async def test_conditional_write_honors_the_last_refresh_guard(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    refreshed_at = utcnow() - timedelta(minutes=10)
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1", last_refresh=refreshed_at)
    stored = await _stored_ciphertext(session_factory, encryptor, GEMINI_PROVIDER, "k1")

    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        stale_guard = await repo.mark_reauth_required_if_unchanged(
            GEMINI_PROVIDER.key,
            "k1",
            expected_access_token_encrypted=stored,
            expected_last_refresh=refreshed_at + timedelta(minutes=5),
        )
        assert stale_guard is False
        row = await repo.get(GEMINI_PROVIDER.key, "k1")
        assert row is not None
        assert repo.to_snapshot(row).state is ProviderAccountState.ACTIVE

        matched = await repo.mark_reauth_required_if_unchanged(
            GEMINI_PROVIDER.key,
            "k1",
            expected_access_token_encrypted=stored,
            expected_last_refresh=refreshed_at,
        )
        assert matched is True
        moved_row = await repo.get(GEMINI_PROVIDER.key, "k1")
        assert moved_row is not None
        assert repo.to_snapshot(moved_row).state is ProviderAccountState.REAUTH_REQUIRED


@pytest.mark.asyncio
@pytest.mark.parametrize("operator_state", [ProviderAccountState.PAUSED, ProviderAccountState.BANNED])
async def test_operator_state_wins_over_stale_auth_rejection(
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    operator_state: ProviderAccountState,
) -> None:
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1")
    stored = await _stored_ciphertext(session_factory, encryptor, GEMINI_PROVIDER, "k1")

    # The operator moves the account while no lease is out; the ciphertext is untouched.
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1", operator_state)

    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        applied = await repo.mark_reauth_required_if_unchanged(
            GEMINI_PROVIDER.key, "k1", expected_access_token_encrypted=stored
        )
        assert applied is False
        row = await repo.get(GEMINI_PROVIDER.key, "k1")
        assert row is not None
        assert repo.to_snapshot(row).state is operator_state


@pytest.mark.asyncio
async def test_plaintext_and_ciphertext_stay_off_every_surface(
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    clock: _FakeClock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1")
    pool = _pool(session_factory, encryptor, clock)
    caplog.set_level(logging.DEBUG)

    first = await pool.acquire(GEMINI_PROVIDER)
    assert first is not None

    # A winner whose ciphertext no longer decrypts fails with identity-only wording.
    async with session_factory() as session:
        await session.execute(
            text("UPDATE provider_accounts SET access_token_encrypted = X'0000' WHERE account_key = 'k1'")
        )
        await session.commit()
    with pytest.raises(AccountProviderError) as decrypt_error:
        await pool.acquire(GEMINI_PROVIDER)
    message = str(decrypt_error.value)
    assert ACCESS not in message and REFRESH not in message and ID_TOKEN not in message
    assert CIPHERTEXT_MARK not in message
    assert "k1" in message

    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k2")
    lease = await pool.acquire(GEMINI_PROVIDER)
    assert lease is not None
    assert lease.account_key == "k2"
    assert lease.credentials.access_token == ACCESS

    rendered = f"{lease} {lease!r}"
    assert ACCESS not in rendered
    assert REFRESH not in rendered
    assert ID_TOKEN not in rendered
    assert CIPHERTEXT_MARK not in rendered

    applied = await pool.report_auth_rejected(lease)
    assert applied is True

    async with session_factory() as session:
        blobs = (
            await session.execute(
                text(
                    "SELECT access_token_encrypted, refresh_token_encrypted, id_token_encrypted "
                    "FROM provider_accounts WHERE account_key = 'k2'"
                )
            )
        ).one()
    for blob in blobs:
        assert blob is None or (blob.startswith(CIPHERTEXT_MARK.encode()) and ACCESS.encode() not in blob)

    assert ACCESS not in caplog.text
    assert REFRESH not in caplog.text
    assert ID_TOKEN not in caplog.text
    assert CIPHERTEXT_MARK not in caplog.text


@pytest.mark.asyncio
async def test_store_rows_are_not_written_by_the_pool(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: _FakeClock
) -> None:
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "k1")
    pool = _pool(session_factory, encryptor, clock)

    lease = await pool.acquire(GEMINI_PROVIDER)
    assert lease is not None
    pool.report_failure(lease, ServingFailureKind.QUOTA_EXHAUSTED)
    pool.release(lease)

    async with session_factory() as session:
        row = await session.get(ProviderAccount, (GEMINI_PROVIDER.key.value, "k1"))
        assert row is not None
        assert row.state == ProviderAccountState.ACTIVE.value
        assert row.updated_at is not None


@pytest.mark.parametrize("provider", [GEMINI_PROVIDER, ANTIGRAVITY_PROVIDER])
@pytest.mark.parametrize("rotated_refresh", [None, "rotated-refresh-fixture"])
async def test_rotation_persists_a_new_serving_generation(session_factory, encryptor, clock, rotated_refresh, provider):
    await _seed(session_factory, encryptor, provider, "rotation-fixture", provider_project_id="project-fixture")
    pool = _pool(session_factory, encryptor, clock)
    original = await pool.acquire(provider)
    assert original is not None
    expiry = datetime(2027, 1, 1, tzinfo=timezone.utc)
    replacement = await pool.persist_rotation(
        original, access_token="rotated-access-fixture", refresh_token=rotated_refresh, access_expires_at=expiry
    )
    assert replacement is not None
    assert replacement.identity == original.identity
    assert replacement.credentials.refresh_token == (rotated_refresh or REFRESH)
    assert replacement.credentials.id_token == ID_TOKEN
    assert replacement.provider_project_id == "project-fixture"
    assert replacement.access_expires_at == expiry.replace(tzinfo=None)
    stored = await pool.acquire(provider)
    assert stored == replacement
    assert stored is not None and stored.credentials.access_token == "rotated-access-fixture"
    assert stored.expected_access_token_encrypted != original.expected_access_token_encrypted
    assert b"rotated-access-fixture" not in stored.expected_access_token_encrypted
    assert await pool.report_auth_rejected(original) is False
    assert await pool.report_auth_rejected(replacement) is True


@pytest.mark.parametrize("intervening", ["pause", "reimport", "rotation"])
async def test_rotation_drops_stale_writes(session_factory, encryptor, clock, intervening):
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "gemini")
    pool = _pool(session_factory, encryptor, clock)
    original = await pool.acquire(GEMINI_PROVIDER)
    assert original is not None
    expiry = datetime(2027, 1, 1)
    if intervening == "rotation":
        assert (
            await pool.persist_rotation(
                original, access_token="winner-fixture", refresh_token=None, access_expires_at=expiry
            )
            is not None
        )
    elif intervening == "pause":
        async with session_factory() as session:
            repo = ProviderAccountRepository(session, encryptor)
            row = await repo.get(GEMINI_PROVIDER.key, "gemini")
            assert row is not None
            row.state = ProviderAccountState.PAUSED.value
            await session.commit()
    else:
        await _seed(session_factory, encryptor, GEMINI_PROVIDER, "gemini", access="reimport-fixture")
    expected = await _stored_ciphertext(session_factory, encryptor, GEMINI_PROVIDER, "gemini")
    assert (
        await pool.persist_rotation(
            original, access_token="stale-fixture", refresh_token="stale-refresh-fixture", access_expires_at=expiry
        )
        is None
    )
    assert await _stored_ciphertext(session_factory, encryptor, GEMINI_PROVIDER, "gemini") == expected


@pytest.mark.asyncio
async def test_copilot_reimport_invalidates_stale_health_without_refresh_token(session_factory, encryptor, clock):
    pool = _pool(session_factory, encryptor, clock)
    original = None
    for credential in ("original-fixture", "replacement-fixture"):
        async with session_factory() as session:
            repo = ProviderAccountRepository(session, encryptor)
            await repo.upsert(_snapshot(GITHUB_COPILOT_PROVIDER, "same-account"), access_token=credential)
        if credential == "original-fixture":
            original = await pool.acquire(GITHUB_COPILOT_PROVIDER)
    assert original is not None
    assert original.credentials.refresh_token is None
    assert await pool.report_auth_rejected(original) is False
    current = await pool.acquire(GITHUB_COPILOT_PROVIDER)
    assert current is not None
    assert current.credentials.access_token == "replacement-fixture"
    assert current.credentials.refresh_token is None
    assert await pool.report_auth_rejected(current) is True


@pytest.mark.asyncio
async def test_cursor_lease_health_does_not_affect_grok_with_same_account_key(session_factory, encryptor, clock):
    account_key = "shared-key-fixture"
    await _seed(session_factory, encryptor, CURSOR_PROVIDER, account_key)
    await _seed(session_factory, encryptor, GROK_PROVIDER, account_key)
    pool = _pool(session_factory, encryptor, clock)
    cursor = await pool.acquire(CURSOR_PROVIDER)
    assert cursor is not None
    assert await pool.report_auth_rejected(cursor)
    assert await pool.acquire(CURSOR_PROVIDER) is None
    grok = await pool.acquire(GROK_PROVIDER)
    assert grok is not None
    assert grok.identity == (GROK_PROVIDER.key.value, account_key)
