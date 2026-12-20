"""Store-level behavior of the provider-account repository.

Every test runs on a throwaway in-memory SQLite database built through
``Base.metadata.create_all``; plaintext tokens exist only as call arguments.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.crypto import TokenEncryptor
from app.core.utils.time import utcnow
from app.db.models import Base, ProviderAccount
from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.descriptors import (
    ANTIGRAVITY_PROVIDER,
    CURSOR_PROVIDER,
    GEMINI_PROVIDER,
    OPENAI_CODEX_PROVIDER,
    ProviderDescriptor,
    ProviderKey,
)
from app.modules.account_providers.errors import AccountProviderError, UnknownProviderError
from app.modules.account_providers.registry import build_registry
from app.modules.account_providers.repository import (
    ProviderAccountCredentials,
    ProviderAccountRepository,
)
from app.modules.account_providers.states import ProviderAccountState

pytestmark = pytest.mark.unit

FOUR_MINUTES = timedelta(minutes=4)


def _snapshot(
    provider: ProviderDescriptor,
    account_key: str = "acct-google-1",
    state: ProviderAccountState = ProviderAccountState.ACTIVE,
) -> ProviderAccountSnapshot:
    return ProviderAccountSnapshot(provider=provider, account_key=account_key, state=state)


@pytest.fixture
async def session_factory() -> AsyncIterator[Callable[[], AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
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


def _repository(session: AsyncSession, encryptor: TokenEncryptor) -> ProviderAccountRepository:
    return ProviderAccountRepository(session, encryptor)


@pytest.mark.asyncio
async def test_upsert_stores_encrypted_row_and_maps_domain_snapshot(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    refreshed_at = utcnow() - FOUR_MINUTES
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        row = await repo.upsert(
            _snapshot(ANTIGRAVITY_PROVIDER, "acct-1", ProviderAccountState.ACTIVE),
            email="user@gmail.com",
            display_name="Primary Google account",
            identity_subject="google-sub-123",
            access_token="access-plain",
            refresh_token="refresh-plain",
            id_token="id-plain",
            last_refresh=refreshed_at,
        )

        assert row.provider_key == ProviderKey.ANTIGRAVITY.value
        assert row.account_key == "acct-1"
        assert row.state == ProviderAccountState.ACTIVE.value
        assert row.email == "user@gmail.com"
        assert row.display_name == "Primary Google account"
        assert row.identity_subject == "google-sub-123"
        assert row.last_refresh == refreshed_at
        assert row.created_at is not None
        assert row.updated_at is not None

        snapshot = repo.to_snapshot(row)
        assert snapshot.identity == (ProviderKey.ANTIGRAVITY.value, "acct-1")
        assert snapshot.state is ProviderAccountState.ACTIVE
        assert snapshot.provider is ANTIGRAVITY_PROVIDER

        assert repo.decrypt_credentials(row) == ProviderAccountCredentials(
            access_token="access-plain",
            refresh_token="refresh-plain",
            id_token="id-plain",
        )


@pytest.mark.asyncio
async def test_upsert_replaces_credentials_and_state_for_same_identity(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        await repo.upsert(
            _snapshot(ANTIGRAVITY_PROVIDER, "acct-1", ProviderAccountState.ACTIVE),
            email="old@gmail.com",
            access_token="access-old",
            refresh_token="refresh-old",
            id_token="id-old",
        )
        replaced = await repo.upsert(
            _snapshot(ANTIGRAVITY_PROVIDER, "acct-1", ProviderAccountState.PAUSED),
            email="new@gmail.com",
            access_token="access-new",
            refresh_token="refresh-new",
            id_token="id-new",
        )

        rows = (await session.execute(select(func.count()).select_from(ProviderAccount))).scalar_one()
        assert rows == 1
        assert replaced.state == ProviderAccountState.PAUSED.value
        assert replaced.email == "new@gmail.com"
        assert repo.to_snapshot(replaced).state is ProviderAccountState.PAUSED
        assert repo.decrypt_credentials(replaced) == ProviderAccountCredentials(
            access_token="access-new",
            refresh_token="refresh-new",
            id_token="id-new",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("state", list(ProviderAccountState))
async def test_every_declared_lifecycle_state_round_trips(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, state: ProviderAccountState
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        row = await repo.upsert(
            _snapshot(GEMINI_PROVIDER, "acct-state", state),
            access_token="a",
            refresh_token="r",
        )
        assert repo.to_snapshot(row).state is state


@pytest.mark.asyncio
async def test_same_account_key_on_two_providers_stays_two_independent_rows(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        await repo.upsert(
            _snapshot(GEMINI_PROVIDER, "acct-google-1", ProviderAccountState.ACTIVE),
            access_token="gemini-access",
            refresh_token="gemini-refresh",
        )
        banned = await repo.upsert(
            _snapshot(ANTIGRAVITY_PROVIDER, "acct-google-1", ProviderAccountState.BANNED),
            access_token="antigravity-access",
            refresh_token="antigravity-refresh",
        )

        rows = await repo.list()
        assert sorted((row.provider_key, row.account_key) for row in rows) == [
            (ProviderKey.ANTIGRAVITY.value, "acct-google-1"),
            (ProviderKey.GEMINI.value, "acct-google-1"),
        ]
        # The ban is scoped to the antigravity row; the Gemini row stays active.
        gemini_row = await repo.get(ProviderKey.GEMINI, "acct-google-1")
        assert gemini_row is not None
        assert repo.to_snapshot(gemini_row).state is ProviderAccountState.ACTIVE
        assert repo.to_snapshot(banned).state is ProviderAccountState.BANNED


@pytest.mark.asyncio
async def test_list_orders_by_identity_and_filters_by_provider(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        for provider, account_key in (
            (ANTIGRAVITY_PROVIDER, "acct-b"),
            (GEMINI_PROVIDER, "acct-a"),
            (ANTIGRAVITY_PROVIDER, "acct-a"),
        ):
            await repo.upsert(_snapshot(provider, account_key), access_token="a", refresh_token="r")

        everything = await repo.list()
        assert [(row.provider_key, row.account_key) for row in everything] == [
            (ProviderKey.ANTIGRAVITY.value, "acct-a"),
            (ProviderKey.ANTIGRAVITY.value, "acct-b"),
            (ProviderKey.GEMINI.value, "acct-a"),
        ]
        gemini_only = await repo.list(ProviderKey.GEMINI)
        assert [(row.provider_key, row.account_key) for row in gemini_only] == [(ProviderKey.GEMINI.value, "acct-a")]


@pytest.mark.asyncio
async def test_unknown_provider_key_raises_safe_error(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        with pytest.raises(UnknownProviderError):
            await repo.get("no_such_provider", "acct-1")
        with pytest.raises(UnknownProviderError):
            await repo.list("no_such_provider")
        with pytest.raises(UnknownProviderError):
            await repo.delete("no_such_provider", "acct-1")


@pytest.mark.asyncio
async def test_upsert_validates_provider_against_the_configured_registry(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = ProviderAccountRepository(
            session,
            encryptor,
            registry=build_registry([OPENAI_CODEX_PROVIDER]),
        )
        with pytest.raises(UnknownProviderError):
            await repo.upsert(
                _snapshot(GEMINI_PROVIDER, "acct-1"),
                access_token="a",
                refresh_token="r",
            )
        assert (await repo.list()) == []


@pytest.mark.asyncio
async def test_delete_is_explicit_and_reports_missing_rows(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        await repo.upsert(
            _snapshot(ANTIGRAVITY_PROVIDER, "acct-1"),
            access_token="a",
            refresh_token="r",
        )

        assert await repo.delete(ProviderKey.ANTIGRAVITY, "acct-1") is True
        assert await repo.get(ProviderKey.ANTIGRAVITY, "acct-1") is None
        assert await repo.delete(ProviderKey.ANTIGRAVITY, "acct-1") is False


@pytest.mark.asyncio
async def test_stored_token_blobs_never_contain_plaintext(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        row = await repo.upsert(
            _snapshot(ANTIGRAVITY_PROVIDER, "acct-1"),
            email="user@gmail.com",
            access_token="access-plain",
            refresh_token="refresh-plain",
            id_token="id-plain",
        )
        blobs = (
            await session.execute(
                text(
                    "SELECT access_token_encrypted, refresh_token_encrypted, id_token_encrypted "
                    "FROM provider_accounts WHERE provider_key = :provider AND account_key = :account"
                ),
                {"provider": ProviderKey.ANTIGRAVITY.value, "account": "acct-1"},
            )
        ).one()

    for blob, plaintext in zip(blobs, ("access-plain", "refresh-plain", "id-plain"), strict=True):
        assert isinstance(blob, bytes) and blob.startswith(b"gAAAA")  # Fernet ciphertext
        assert plaintext.encode() not in blob
        assert plaintext not in str(row.email)


@pytest.mark.asyncio
async def test_optional_refresh_profile_stores_a_null_refresh_column(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        row = await repo.upsert(
            _snapshot(CURSOR_PROVIDER, "cursor-acct-1"),
            access_token="access-plain",
        )

        assert row.refresh_token_encrypted is None
        assert row.access_token_encrypted.startswith(b"gAAAA")
        assert repo.decrypt_credentials(row) == ProviderAccountCredentials(
            access_token="access-plain",
            refresh_token=None,
            id_token=None,
        )


@pytest.mark.asyncio
async def test_optional_refresh_null_is_replaced_by_a_later_upsert(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        await repo.upsert(
            _snapshot(CURSOR_PROVIDER, "cursor-acct-1"),
            access_token="access-old",
        )
        replaced = await repo.upsert(
            _snapshot(CURSOR_PROVIDER, "cursor-acct-1"),
            access_token="access-new",
            refresh_token="refresh-new",
        )

        assert repo.decrypt_credentials(replaced) == ProviderAccountCredentials(
            access_token="access-new",
            refresh_token="refresh-new",
            id_token=None,
        )
        # The reverse rotation also replaces in place: a refresh value never
        # survives as a leftover when the fresh import omits one.
        cleared = await repo.upsert(
            _snapshot(CURSOR_PROVIDER, "cursor-acct-1"),
            access_token="access-newest",
        )
        assert cleared.refresh_token_encrypted is None
        assert repo.decrypt_credentials(cleared).access_token == "access-newest"


@pytest.mark.asyncio
async def test_required_refresh_profile_refuses_an_omitted_refresh_token(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        with pytest.raises(AccountProviderError) as error:
            await repo.upsert(
                _snapshot(GEMINI_PROVIDER, "acct-google-1"),
                access_token="access-plain",
            )

        assert "refresh token" in str(error.value)
        assert "access-plain" not in str(error.value)
        assert (await repo.list()) == []


@pytest.mark.asyncio
async def test_id_token_is_optional(session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        row = await repo.upsert(
            _snapshot(GEMINI_PROVIDER, "acct-1"),
            access_token="a",
            refresh_token="r",
        )
        assert row.id_token_encrypted is None
        credentials = repo.decrypt_credentials(row)
        assert credentials == ProviderAccountCredentials(access_token="a", refresh_token="r", id_token=None)
        assert repo.to_snapshot(row).identity == (ProviderKey.GEMINI.value, "acct-1")


@pytest.mark.asyncio
async def test_last_refresh_defaults_to_now_when_omitted(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        row = await repo.upsert(
            _snapshot(GEMINI_PROVIDER, "acct-1"),
            access_token="a",
            refresh_token="r",
        )
        assert utcnow() - row.last_refresh < timedelta(minutes=1)


@pytest.mark.asyncio
async def test_undeclared_stored_state_fails_closed_with_safe_error(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        await repo.upsert(
            _snapshot(ANTIGRAVITY_PROVIDER, "acct-1"),
            access_token="access-plain",
            refresh_token="refresh-plain",
        )
        await session.execute(
            text("UPDATE provider_accounts SET state = 'archived' WHERE provider_key = 'antigravity'")
        )
        await session.commit()

        with pytest.raises(AccountProviderError) as get_error:
            await repo.get(ProviderKey.ANTIGRAVITY, "acct-1")
        assert not isinstance(get_error.value, UnknownProviderError)
        assert "archived" in str(get_error.value)
        assert "access-plain" not in str(get_error.value)

        with pytest.raises(AccountProviderError):
            await repo.list()
        with pytest.raises(AccountProviderError):
            await repo.list(ProviderKey.ANTIGRAVITY)

        row = await session.get(ProviderAccount, (ProviderKey.ANTIGRAVITY.value, "acct-1"))
        assert row is not None
        with pytest.raises(AccountProviderError):
            repo.to_snapshot(row)


async def test_set_provider_project_id_stamps_only_the_matching_credential_generation(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        row = await repo.upsert(
            _snapshot(ANTIGRAVITY_PROVIDER, "acct-1", ProviderAccountState.ACTIVE),
            access_token="access-plain",
            refresh_token="refresh-plain",
            access_expires_at=utcnow() + FOUR_MINUTES,
        )

        assert (
            await repo.set_provider_project_id_if_unchanged(
                ProviderKey.ANTIGRAVITY,
                "acct-1",
                expected_access_token_encrypted=row.access_token_encrypted,
                provider_project_id="proj-proven-1",
            )
            is True
        )

        stamped = await repo.get(ProviderKey.ANTIGRAVITY, "acct-1")
        assert stamped is not None
        assert stamped.provider_project_id == "proj-proven-1"
        # Only the project column moved: lifecycle state, credentials and the
        # access expiry stay exactly as stored.
        assert stamped.state == ProviderAccountState.ACTIVE.value
        assert stamped.access_expires_at == row.access_expires_at
        assert repo.decrypt_credentials(stamped) == ProviderAccountCredentials(
            access_token="access-plain",
            refresh_token="refresh-plain",
            id_token=None,
        )


async def test_set_provider_project_id_refuses_a_fresher_reimport(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        original = await repo.upsert(
            _snapshot(ANTIGRAVITY_PROVIDER, "acct-1", ProviderAccountState.ACTIVE),
            access_token="access-plain",
            refresh_token="refresh-plain",
        )
        # Capture the guard bytes before the reimport: the upsert mutates the
        # identity-mapped row in place, and a reimport re-encrypts even the
        # same token values, so the stored ciphertext moves to a new
        # generation.
        expected_ciphertext = original.access_token_encrypted
        reimported_expiry = utcnow() + FOUR_MINUTES
        await repo.upsert(
            _snapshot(ANTIGRAVITY_PROVIDER, "acct-1", ProviderAccountState.ACTIVE),
            access_token="access-refreshed",
            refresh_token="refresh-refreshed",
            access_expires_at=reimported_expiry,
            provider_project_id="proj-from-reimport",
        )

        assert (
            await repo.set_provider_project_id_if_unchanged(
                ProviderKey.ANTIGRAVITY,
                "acct-1",
                expected_access_token_encrypted=expected_ciphertext,
                provider_project_id="proj-proven-stale",
            )
            is False
        )

        row = await repo.get(ProviderKey.ANTIGRAVITY, "acct-1")
        assert row is not None
        # The reimported project and access expiry stay exactly as reimported.
        assert row.provider_project_id == "proj-from-reimport"
        assert row.access_expires_at == reimported_expiry


async def test_set_provider_project_id_refuses_a_missing_row(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        repo = _repository(session, encryptor)
        assert (
            await repo.set_provider_project_id_if_unchanged(
                ProviderKey.ANTIGRAVITY,
                "absent-account",
                expected_access_token_encrypted=b"no-such-ciphertext",
                provider_project_id="proj-proven-1",
            )
            is False
        )
