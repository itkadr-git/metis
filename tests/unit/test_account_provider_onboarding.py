"""Onboarding behavior of the provider-account onboarding service.

Every test runs against its own throwaway in-memory SQLite database built
through ``Base.metadata.create_all`` -- a real SQLAlchemy engine per test,
no shared state and no repository stubs. Plaintext tokens exist only as call
arguments; persistence assertions read the raw ciphertext columns, and
rendering assertions read ``repr``/``str`` of the public payload, result,
and error surfaces.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Any, Final

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.crypto import TokenEncryptor
from app.db.models import Base, ProviderAccount
from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.descriptors import OPENAI_CODEX_PROVIDER, ProviderKey
from app.modules.account_providers.errors import (
    AccountProviderError,
    InvalidAccountIdentityError,
    UnknownProviderError,
)
from app.modules.account_providers.onboarding import (
    DuplicateProviderAccountIdentityError,
    IncompleteProviderAccountCredentialsError,
    OnboardedProviderAccount,
    ProviderAccountImport,
    ProviderAccountOnboardingService,
)
from app.modules.account_providers.registry import DEFAULT_REGISTRY, build_registry
from app.modules.account_providers.repository import ProviderAccountCredentials, ProviderAccountRepository
from app.modules.account_providers.states import ProviderAccountState, ProviderStateTransitionError

pytestmark = pytest.mark.unit

ACCESS_PLAIN = "access-plain"
REFRESH_PLAIN = "refresh-plain"
ID_PLAIN = "id-plain"
ROTATED_ACCESS = "access-rotated"
ROTATED_REFRESH = "refresh-rotated"
PLAINTEXT_TOKENS: Final[tuple[str, ...]] = (ACCESS_PLAIN, REFRESH_PLAIN, ID_PLAIN, ROTATED_ACCESS, ROTATED_REFRESH)


def _import(
    provider: str | ProviderKey = ProviderKey.GEMINI,
    account_key: str = "acct-google-1",
    subject: str | None = "sub-google-1",
    access_token: str = ACCESS_PLAIN,
    refresh_token: str | None = REFRESH_PLAIN,
    id_token: str | None = ID_PLAIN,
    email: str | None = "user@gmail.com",
    display_name: str | None = "Primary Google account",
    access_expires_at: datetime | None = None,
    provider_project_id: str | None = None,
) -> ProviderAccountImport:
    return ProviderAccountImport(
        provider_key=provider,
        account_key=account_key,
        access_token=access_token,
        refresh_token=refresh_token,
        id_token=id_token,
        email=email,
        display_name=display_name,
        identity_subject=subject,
        access_expires_at=access_expires_at,
        provider_project_id=provider_project_id,
    )


def _snapshot(
    provider_key: ProviderKey,
    account_key: str = "acct-google-1",
    state: ProviderAccountState = ProviderAccountState.ACTIVE,
) -> ProviderAccountSnapshot:
    return ProviderAccountSnapshot(provider=DEFAULT_REGISTRY.get(provider_key), account_key=account_key, state=state)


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
async def session(session_factory: Callable[[], AsyncSession]) -> AsyncIterator[AsyncSession]:
    async with session_factory() as session:
        yield session


@pytest.fixture
def encryptor() -> TokenEncryptor:
    return TokenEncryptor(key=Fernet.generate_key())


@pytest.fixture
def repository(session: AsyncSession, encryptor: TokenEncryptor) -> ProviderAccountRepository:
    return ProviderAccountRepository(session, encryptor)


@pytest.fixture
def service(repository: ProviderAccountRepository) -> ProviderAccountOnboardingService:
    return ProviderAccountOnboardingService(repository)


async def _stored_row_count(session: AsyncSession) -> int:
    return (await session.execute(select(func.count()).select_from(ProviderAccount))).scalar_one()


# --------------------------------------------------------------------- first import


@pytest.mark.asyncio
async def test_first_import_lands_one_active_record_mapped_to_the_domain(
    service: ProviderAccountOnboardingService, repository: ProviderAccountRepository
) -> None:
    result = await service.onboard_account(_import())

    assert isinstance(result, OnboardedProviderAccount)
    assert result.created is True
    assert result.previous_state is None
    assert result.snapshot.identity == (ProviderKey.GEMINI.value, "acct-google-1")
    assert result.snapshot.state is ProviderAccountState.ACTIVE
    assert result.snapshot.provider.identity_family.value == "google"

    row = await repository.get(ProviderKey.GEMINI, "acct-google-1")
    assert row is not None
    assert row.email == "user@gmail.com"
    assert row.display_name == "Primary Google account"
    assert row.identity_subject == "sub-google-1"
    assert repository.decrypt_credentials(row) == ProviderAccountCredentials(
        access_token=ACCESS_PLAIN,
        refresh_token=REFRESH_PLAIN,
        id_token=ID_PLAIN,
    )


@pytest.mark.asyncio
async def test_import_without_id_token_stores_no_id_ciphertext(
    service: ProviderAccountOnboardingService, repository: ProviderAccountRepository
) -> None:
    result = await service.onboard_account(_import(id_token=None))

    assert result.snapshot.state is ProviderAccountState.ACTIVE
    row = await repository.get(ProviderKey.GEMINI, "acct-google-1")
    assert row is not None
    assert row.id_token_encrypted is None
    assert repository.decrypt_credentials(row) == ProviderAccountCredentials(
        access_token=ACCESS_PLAIN,
        refresh_token=REFRESH_PLAIN,
        id_token=None,
    )


# --------------------------------------------------------------------- reimport


@pytest.mark.asyncio
async def test_reimport_replaces_and_clears_optional_serving_metadata(
    service: ProviderAccountOnboardingService, repository: ProviderAccountRepository
) -> None:
    expires_at = datetime(2027, 1, 2, 3, 4, 5)
    await service.onboard_account(_import(access_expires_at=expires_at, provider_project_id="project-one"))
    initial = await repository.get(ProviderKey.GEMINI, "acct-google-1")
    assert initial is not None
    assert initial.access_expires_at == expires_at
    assert initial.provider_project_id == "project-one"

    await service.onboard_account(_import())

    row = await repository.get(ProviderKey.GEMINI, "acct-google-1")
    assert row is not None
    assert row.access_expires_at is None
    assert row.provider_project_id is None
    assert len(await repository.list(ProviderKey.GEMINI)) == 1


@pytest.mark.asyncio
async def test_reimport_rotates_one_row_in_place_and_reports_no_creation(
    service: ProviderAccountOnboardingService, repository: ProviderAccountRepository, session: AsyncSession
) -> None:
    await service.onboard_account(_import())

    rotated = await service.onboard_account(
        _import(
            account_key="acct-google-1",
            access_token=ROTATED_ACCESS,
            refresh_token=ROTATED_REFRESH,
            email="renamed@gmail.com",
        )
    )

    assert rotated.created is False
    assert rotated.previous_state is ProviderAccountState.ACTIVE
    assert rotated.snapshot.state is ProviderAccountState.ACTIVE
    assert await _stored_row_count(session) == 1
    row = await repository.get(ProviderKey.GEMINI, "acct-google-1")
    assert row is not None
    assert row.email == "renamed@gmail.com"
    assert repository.decrypt_credentials(row) == ProviderAccountCredentials(
        access_token=ROTATED_ACCESS,
        refresh_token=ROTATED_REFRESH,
        id_token=ID_PLAIN,
    )


@pytest.mark.asyncio
async def test_identical_reimport_is_idempotent(
    service: ProviderAccountOnboardingService, repository: ProviderAccountRepository, session: AsyncSession
) -> None:
    first = await service.onboard_account(_import())
    second = await service.onboard_account(_import())

    assert first.created is True
    assert second.created is False
    assert second.previous_state is ProviderAccountState.ACTIVE
    assert second.snapshot.state is ProviderAccountState.ACTIVE
    assert await _stored_row_count(session) == 1
    row = await repository.get(ProviderKey.GEMINI, "acct-google-1")
    assert row is not None
    assert repository.decrypt_credentials(row) == ProviderAccountCredentials(
        access_token=ACCESS_PLAIN,
        refresh_token=REFRESH_PLAIN,
        id_token=ID_PLAIN,
    )


@pytest.mark.asyncio
async def test_fresh_credentials_clear_reauth_required(
    service: ProviderAccountOnboardingService, repository: ProviderAccountRepository
) -> None:
    await repository.upsert(
        _snapshot(ProviderKey.GEMINI, "acct-google-1", ProviderAccountState.REAUTH_REQUIRED),
        access_token="stale-access",
        refresh_token="stale-refresh",
    )

    result = await service.onboard_account(_import())

    assert result.created is False
    assert result.previous_state is ProviderAccountState.REAUTH_REQUIRED
    assert result.snapshot.state is ProviderAccountState.ACTIVE
    row = await repository.get(ProviderKey.GEMINI, "acct-google-1")
    assert row is not None
    assert repository.decrypt_credentials(row).access_token == ACCESS_PLAIN


@pytest.mark.asyncio
@pytest.mark.parametrize("seeded_state", [ProviderAccountState.ACTIVE, ProviderAccountState.PAUSED])
async def test_reimport_keeps_active_and_paused_stored_states(
    service: ProviderAccountOnboardingService,
    repository: ProviderAccountRepository,
    seeded_state: ProviderAccountState,
) -> None:
    await repository.upsert(
        _snapshot(ProviderKey.GEMINI, "acct-google-1", seeded_state),
        access_token="stale-access",
        refresh_token="stale-refresh",
    )

    result = await service.onboard_account(_import())

    assert result.created is False
    assert result.previous_state is seeded_state
    assert result.snapshot.state is seeded_state
    row = await repository.get(ProviderKey.GEMINI, "acct-google-1")
    assert row is not None
    # Credentials rotate in place; only the lifecycle state is preserved.
    assert repository.decrypt_credentials(row).access_token == ACCESS_PLAIN


@pytest.mark.asyncio
@pytest.mark.parametrize("seeded_state", [ProviderAccountState.BANNED, ProviderAccountState.RETIRED])
async def test_banned_and_retired_records_refuse_reimport_without_writes(
    service: ProviderAccountOnboardingService,
    repository: ProviderAccountRepository,
    session: AsyncSession,
    seeded_state: ProviderAccountState,
) -> None:
    await repository.upsert(
        _snapshot(ProviderKey.GEMINI, "acct-google-1", seeded_state),
        access_token="stale-access",
        refresh_token="stale-refresh",
    )

    with pytest.raises(ProviderStateTransitionError) as error:
        await service.onboard_account(_import())

    assert isinstance(error.value, AccountProviderError)
    assert seeded_state.value in str(error.value)
    assert ProviderAccountState.ACTIVE.value in str(error.value)
    assert ACCESS_PLAIN not in str(error.value)
    assert await _stored_row_count(session) == 1
    row = await repository.get(ProviderKey.GEMINI, "acct-google-1")
    assert row is not None
    assert repository.to_snapshot(row).state is seeded_state
    assert repository.decrypt_credentials(row).access_token == "stale-access"


# ---------------------------------------------------------------- duplicate identity


@pytest.mark.asyncio
async def test_duplicate_subject_under_a_new_account_key_is_refused(
    service: ProviderAccountOnboardingService, repository: ProviderAccountRepository, session: AsyncSession
) -> None:
    await service.onboard_account(_import(account_key="acct-google-1"))

    with pytest.raises(DuplicateProviderAccountIdentityError) as error:
        await service.onboard_account(_import(account_key="acct-google-2"))

    assert isinstance(error.value, AccountProviderError)
    assert error.value.provider_key == ProviderKey.GEMINI.value
    assert error.value.account_key == "acct-google-2"
    assert error.value.existing_account_key == "acct-google-1"
    assert ACCESS_PLAIN not in str(error.value)
    assert await _stored_row_count(session) == 1
    row = await repository.get(ProviderKey.GEMINI, "acct-google-1")
    assert row is not None
    assert repository.decrypt_credentials(row).access_token == ACCESS_PLAIN


@pytest.mark.asyncio
async def test_own_subject_and_subjectless_imports_do_not_conflict(
    service: ProviderAccountOnboardingService, session: AsyncSession
) -> None:
    await service.onboard_account(_import(account_key="acct-google-1"))

    own_key_again = await service.onboard_account(_import(account_key="acct-google-1"))
    assert own_key_again.created is False

    await service.onboard_account(_import(account_key="acct-google-2", subject=None))
    await service.onboard_account(_import(account_key="acct-google-3", subject=None))
    assert await _stored_row_count(session) == 3


@pytest.mark.asyncio
async def test_same_subject_stays_independent_across_providers(
    service: ProviderAccountOnboardingService, session: AsyncSession
) -> None:
    gemini = await service.onboard_account(_import(provider=ProviderKey.GEMINI, account_key="acct-google-1"))

    antigravity = await service.onboard_account(_import(provider=ProviderKey.ANTIGRAVITY, account_key="acct-google-1"))

    assert gemini.created is True
    assert antigravity.created is True
    assert antigravity.snapshot.identity == (ProviderKey.ANTIGRAVITY.value, "acct-google-1")
    assert await _stored_row_count(session) == 2


# ------------------------------------------------- refresh credential profile


@pytest.mark.asyncio
async def test_optional_profile_provider_imports_without_a_refresh_token(
    service: ProviderAccountOnboardingService, repository: ProviderAccountRepository
) -> None:
    result = await service.onboard_account(
        _import(provider=ProviderKey.CURSOR, account_key="cursor-1", subject="cursor-sub-1", refresh_token=None)
    )

    assert result.snapshot.identity == (ProviderKey.CURSOR.value, "cursor-1")
    assert result.snapshot.state is ProviderAccountState.ACTIVE
    row = await repository.get(ProviderKey.CURSOR, "cursor-1")
    assert row is not None
    assert row.refresh_token_encrypted is None
    assert repository.decrypt_credentials(row) == ProviderAccountCredentials(
        access_token=ACCESS_PLAIN,
        refresh_token=None,
        id_token=ID_PLAIN,
    )


@pytest.mark.asyncio
async def test_optional_profile_reimport_rotates_null_refresh_to_value_and_back(
    service: ProviderAccountOnboardingService, repository: ProviderAccountRepository
) -> None:
    await service.onboard_account(
        _import(provider=ProviderKey.CURSOR, account_key="cursor-1", subject="cursor-sub-1", refresh_token=None)
    )

    minted = await service.onboard_account(
        _import(
            provider=ProviderKey.CURSOR,
            account_key="cursor-1",
            subject="cursor-sub-1",
            refresh_token=ROTATED_REFRESH,
        )
    )
    assert minted.created is False
    row = await repository.get(ProviderKey.CURSOR, "cursor-1")
    assert row is not None
    assert repository.decrypt_credentials(row).refresh_token == ROTATED_REFRESH

    cleared = await service.onboard_account(
        _import(provider=ProviderKey.CURSOR, account_key="cursor-1", subject="cursor-sub-1", refresh_token=None)
    )
    assert cleared.created is False
    row = await repository.get(ProviderKey.CURSOR, "cursor-1")
    assert row is not None
    assert row.refresh_token_encrypted is None


@pytest.mark.asyncio
async def test_required_profile_provider_refuses_an_absent_refresh_token(
    service: ProviderAccountOnboardingService, repository: ProviderAccountRepository
) -> None:
    with pytest.raises(IncompleteProviderAccountCredentialsError) as error:
        await service.onboard_account(_import(refresh_token=None))

    assert error.value.role == "refresh token"
    assert error.value.provider_key == ProviderKey.GEMINI.value
    assert REFRESH_PLAIN not in str(error.value)
    assert await repository.list() == []


@pytest.mark.asyncio
async def test_optional_profile_provider_accepts_a_provided_refresh_token(
    service: ProviderAccountOnboardingService, repository: ProviderAccountRepository
) -> None:
    await service.onboard_account(
        _import(
            provider=ProviderKey.CURSOR,
            account_key="cursor-1",
            subject="cursor-sub-1",
            refresh_token=REFRESH_PLAIN,
            id_token=None,
        )
    )

    row = await repository.get(ProviderKey.CURSOR, "cursor-1")
    assert row is not None
    assert row.refresh_token_encrypted is not None
    assert repository.decrypt_credentials(row).refresh_token == REFRESH_PLAIN


# ---------------------------------------------------------------- validation


@pytest.mark.asyncio
async def test_unknown_provider_is_rejected(service: ProviderAccountOnboardingService) -> None:
    with pytest.raises(UnknownProviderError):
        await service.onboard_account(_import(provider="no_such_provider"))


@pytest.mark.asyncio
async def test_scoped_registry_rejects_providers_it_does_not_declare(
    repository: ProviderAccountRepository,
) -> None:
    service = ProviderAccountOnboardingService(repository, registry=build_registry([OPENAI_CODEX_PROVIDER]))

    with pytest.raises(UnknownProviderError):
        await service.onboard_account(_import(provider=ProviderKey.GEMINI))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "expected_role"),
    [
        ({"account_key": ""}, None),
        ({"access_token": ""}, "access token"),
        ({"access_token": "   "}, "access token"),
        ({"refresh_token": ""}, "refresh token"),
        ({"refresh_token": "   "}, "refresh token"),
        ({"provider": ProviderKey.CURSOR, "refresh_token": ""}, "refresh token"),
        ({"provider": ProviderKey.CURSOR, "refresh_token": "   "}, "refresh token"),
        ({"id_token": ""}, "id token"),
    ],
)
async def test_invalid_imports_fail_fast_without_plaintext_in_errors(
    kwargs: dict[str, Any], expected_role: str | None
) -> None:
    with pytest.raises(AccountProviderError) as error:
        _import(**kwargs)

    message = str(error.value)
    if expected_role is None:
        assert isinstance(error.value, InvalidAccountIdentityError)
    else:
        assert isinstance(error.value, IncompleteProviderAccountCredentialsError)
        assert error.value.role == expected_role
        assert expected_role in message
    for plaintext in PLAINTEXT_TOKENS:
        assert plaintext not in message


# ---------------------------------------------------------------- plaintext surfaces


@pytest.mark.asyncio
async def test_no_public_surface_carries_plaintext_credentials(
    service: ProviderAccountOnboardingService, repository: ProviderAccountRepository, session: AsyncSession
) -> None:
    request = _import()
    assert all(plaintext not in repr(request) for plaintext in PLAINTEXT_TOKENS)
    assert all(plaintext not in str(request.provider_key) for plaintext in PLAINTEXT_TOKENS)

    result = await service.onboard_account(request)
    assert all(plaintext not in repr(result) for plaintext in PLAINTEXT_TOKENS)
    assert all(plaintext not in str(result.snapshot) for plaintext in PLAINTEXT_TOKENS)

    with pytest.raises(DuplicateProviderAccountIdentityError) as error:
        await service.onboard_account(_import(account_key="acct-google-2"))
    rendered = (str(error.value), repr(error.value))
    assert all(plaintext not in surface for plaintext in PLAINTEXT_TOKENS for surface in rendered)

    blobs = (
        await session.execute(
            text(
                "SELECT access_token_encrypted, refresh_token_encrypted, id_token_encrypted "
                "FROM provider_accounts WHERE provider_key = :provider AND account_key = :account"
            ),
            {"provider": ProviderKey.GEMINI.value, "account": "acct-google-1"},
        )
    ).one()
    for blob, plaintext in zip(blobs, (ACCESS_PLAIN, REFRESH_PLAIN, ID_PLAIN), strict=True):
        assert isinstance(blob, bytes) and blob.startswith(b"gAAAA")  # Fernet ciphertext
        assert plaintext.encode() not in blob

    row = await repository.get(ProviderKey.GEMINI, "acct-google-1")
    assert row is not None
    assert repository.decrypt_credentials(row) == ProviderAccountCredentials(
        access_token=ACCESS_PLAIN,
        refresh_token=REFRESH_PLAIN,
        id_token=ID_PLAIN,
    )
