"""Store-level behavior of the provider-activation repository.

Every test runs on a throwaway in-memory SQLite database built through
``Base.metadata.create_all`` with ``PRAGMA foreign_keys=ON`` so the composite
foreign key and its cascade behave exactly as on the migrated store. No test
exercises routing, upstream calls or the public API: activation persistence is
a store-only seam, and its independence from the account lifecycle axis is
asserted directly on the rows.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.crypto import TokenEncryptor
from app.db.models import Base, ProviderActivation
from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.activations import (
    ProviderActivationRepository,
    ProviderActivationStateChange,
)
from app.modules.account_providers.descriptors import (
    ActivationProgram,
    ProviderKey,
)
from app.modules.account_providers.errors import AccountProviderError
from app.modules.account_providers.registry import DEFAULT_REGISTRY
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.states import (
    ProviderAccountState,
    ProviderActivationState,
)

pytestmark = pytest.mark.unit


@pytest.fixture
async def session_factory() -> AsyncIterator[Callable[[], AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    @event.listens_for(engine.sync_engine, "connect")
    def _foreign_keys_on(dbapi_connection, _record) -> None:  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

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


async def _store_account(
    session: AsyncSession,
    encryptor: TokenEncryptor,
    provider_key: ProviderKey,
    account_key: str = "acct-google-1",
    state: ProviderAccountState = ProviderAccountState.ACTIVE,
) -> ProviderAccountRepository:
    repository = ProviderAccountRepository(session, encryptor)
    await repository.upsert(
        ProviderAccountSnapshot(provider=DEFAULT_REGISTRY.get(provider_key), account_key=account_key, state=state),
        access_token=f"access-{account_key}",
        refresh_token=f"refresh-{account_key}",
    )
    return repository


def _repository(session: AsyncSession) -> ProviderActivationRepository:
    return ProviderActivationRepository(session)


@pytest.mark.asyncio
async def test_undeclared_triple_reads_as_not_activated_without_a_row(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_account(session, encryptor, ProviderKey.ANTIGRAVITY, "acct-1")
        repo = _repository(session)

        assert await repo.get(ProviderKey.ANTIGRAVITY, "acct-1", ActivationProgram.ANTIGRAVITY_PROMO) is (
            ProviderActivationState.NOT_ACTIVATED
        )
        rows = await repo.list()
        assert rows == []


@pytest.mark.asyncio
async def test_declared_transitions_persist_and_round_trip(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_account(session, encryptor, ProviderKey.ANTIGRAVITY, "acct-1")
        repo = _repository(session)
        program = ActivationProgram.ANTIGRAVITY_PROMO

        pending = await repo.set_state(ProviderKey.ANTIGRAVITY, "acct-1", program, ProviderActivationState.PENDING)
        assert pending == ProviderActivationStateChange(
            current=ProviderActivationState.NOT_ACTIVATED, target=ProviderActivationState.PENDING, changed=True
        )
        activated = await repo.set_state(ProviderKey.ANTIGRAVITY, "acct-1", program, ProviderActivationState.ACTIVATED)
        assert activated.changed is True
        revoked = await repo.set_state(ProviderKey.ANTIGRAVITY, "acct-1", program, ProviderActivationState.REVOKED)
        assert revoked.changed is True
        again = await repo.set_state(ProviderKey.ANTIGRAVITY, "acct-1", program, ProviderActivationState.PENDING)
        assert again.changed is True

        assert await repo.get(ProviderKey.ANTIGRAVITY, "acct-1", program) is ProviderActivationState.PENDING
        rows = await repo.list(ProviderKey.ANTIGRAVITY, account_key="acct-1")
        assert len(rows) == 1
        assert (rows[0].provider_key, rows[0].account_key, rows[0].program) == (
            ProviderKey.ANTIGRAVITY.value,
            "acct-1",
            program.value,
        )
        assert repo.to_state(rows[0]) is ProviderActivationState.PENDING


@pytest.mark.asyncio
async def test_same_state_request_is_idempotent_and_writes_nothing(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_account(session, encryptor, ProviderKey.ANTIGRAVITY, "acct-1")
        repo = _repository(session)
        program = ActivationProgram.ANTIGRAVITY_PROMO

        first = await repo.set_state(ProviderKey.ANTIGRAVITY, "acct-1", program, ProviderActivationState.ACTIVATED)
        row = (await repo.list())[0]

        second = await repo.set_state(ProviderKey.ANTIGRAVITY, "acct-1", program, ProviderActivationState.ACTIVATED)
        assert first.changed is True
        assert second == ProviderActivationStateChange(
            current=ProviderActivationState.ACTIVATED, target=ProviderActivationState.ACTIVATED, changed=False
        )
        rows = await repo.list()
        assert len(rows) == 1
        assert rows[0].updated_at == row.updated_at

        # The implicit not_activated -> not_activated request never creates a
        # redundant row for an identity with no record.
        await _store_account(session, encryptor, ProviderKey.ANTIGRAVITY, "acct-2")
        untouched = await repo.set_state(
            ProviderKey.ANTIGRAVITY, "acct-2", program, ProviderActivationState.NOT_ACTIVATED
        )
        assert untouched == ProviderActivationStateChange(
            current=ProviderActivationState.NOT_ACTIVATED, target=ProviderActivationState.NOT_ACTIVATED, changed=False
        )
        stored = (await session.execute(select(func.count()).select_from(ProviderActivation))).scalar_one()
        assert stored == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("current", "target"),
    [
        (ProviderActivationState.NOT_ACTIVATED, ProviderActivationState.REVOKED),
        (ProviderActivationState.ACTIVATED, ProviderActivationState.PENDING),
        (ProviderActivationState.ACTIVATED, ProviderActivationState.FAILED),
        (ProviderActivationState.PENDING, ProviderActivationState.REVOKED),
    ],
)
async def test_undeclared_move_raises_and_writes_nothing(
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    current: ProviderActivationState,
    target: ProviderActivationState,
) -> None:
    async with session_factory() as session:
        await _store_account(session, encryptor, ProviderKey.ANTIGRAVITY, "acct-1")
        repo = _repository(session)
        program = ActivationProgram.ANTIGRAVITY_PROMO
        await repo.set_state(ProviderKey.ANTIGRAVITY, "acct-1", program, current)

        with pytest.raises(AccountProviderError):
            await repo.set_state(ProviderKey.ANTIGRAVITY, "acct-1", program, target)

        assert await repo.get(ProviderKey.ANTIGRAVITY, "acct-1", program) is current
        rows = await repo.list()
        # The implicit not_activated start state has no row at all; every
        # stored start state keeps exactly its own row.
        if current is ProviderActivationState.NOT_ACTIVATED:
            assert rows == []
        else:
            assert len(rows) == 1
            assert repo.to_state(rows[0]) is current


@pytest.mark.asyncio
async def test_unknown_provider_and_undeclared_program_are_refused(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_account(session, encryptor, ProviderKey.ANTIGRAVITY, "acct-1")
        await _store_account(session, encryptor, ProviderKey.GEMINI, "acct-google-1")
        repo = _repository(session)

        with pytest.raises(AccountProviderError):
            await repo.get("no_such_provider", "acct-1", ActivationProgram.ANTIGRAVITY_PROMO)
        with pytest.raises(AccountProviderError):
            await repo.list("no_such_provider")
        with pytest.raises(AccountProviderError):
            await repo.set_state(
                "no_such_provider", "acct-1", ActivationProgram.ANTIGRAVITY_PROMO, ProviderActivationState.PENDING
            )

        # The Antigravity promo exists only on Antigravity: Gemini declares no
        # activation programs, so the triple is refused before any read.
        with pytest.raises(AccountProviderError):
            await repo.get(ProviderKey.GEMINI, "acct-google-1", ActivationProgram.ANTIGRAVITY_PROMO)
        with pytest.raises(AccountProviderError):
            await repo.set_state(
                ProviderKey.GEMINI,
                "acct-google-1",
                ActivationProgram.ANTIGRAVITY_PROMO,
                ProviderActivationState.PENDING,
            )
        assert await repo.list() == []


@pytest.mark.asyncio
async def test_activation_and_lifecycle_writes_stay_independent(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        accounts = await _store_account(session, encryptor, ProviderKey.ANTIGRAVITY, "acct-google-1")
        repo = _repository(session)
        program = ActivationProgram.ANTIGRAVITY_PROMO

        await repo.set_state(ProviderKey.ANTIGRAVITY, "acct-google-1", program, ProviderActivationState.ACTIVATED)
        account_row = await accounts.get(ProviderKey.ANTIGRAVITY, "acct-google-1")
        assert account_row is not None
        assert account_row.state == ProviderAccountState.ACTIVE.value

        # Pausing and banning the account leaves the activation record alone.
        await accounts.set_state(ProviderKey.ANTIGRAVITY, "acct-google-1", ProviderAccountState.PAUSED)
        await accounts.set_state(ProviderKey.ANTIGRAVITY, "acct-google-1", ProviderAccountState.BANNED)
        assert await repo.get(ProviderKey.ANTIGRAVITY, "acct-google-1", program) is ProviderActivationState.ACTIVATED
        banned_row = await accounts.get(ProviderKey.ANTIGRAVITY, "acct-google-1")
        assert banned_row is not None
        assert banned_row.state == ProviderAccountState.BANNED.value


@pytest.mark.asyncio
async def test_same_google_account_key_stays_independent_per_provider(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_account(session, encryptor, ProviderKey.ANTIGRAVITY, "acct-google-1")
        await _store_account(session, encryptor, ProviderKey.GEMINI, "acct-google-1")
        repo = _repository(session)
        program = ActivationProgram.ANTIGRAVITY_PROMO

        await repo.set_state(ProviderKey.ANTIGRAVITY, "acct-google-1", program, ProviderActivationState.PENDING)
        rows = await repo.list()
        assert [(row.provider_key, row.account_key) for row in rows] == [
            (ProviderKey.ANTIGRAVITY.value, "acct-google-1")
        ]
        assert await repo.get(ProviderKey.ANTIGRAVITY, "acct-google-1", program) is ProviderActivationState.PENDING
        # The same key on Gemini has no activation axis at all: refused.
        with pytest.raises(AccountProviderError):
            await repo.get(ProviderKey.GEMINI, "acct-google-1", program)


@pytest.mark.asyncio
async def test_deleting_the_account_cascades_to_its_activation_rows(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        accounts = await _store_account(session, encryptor, ProviderKey.ANTIGRAVITY, "acct-1")
        repo = _repository(session)
        program = ActivationProgram.ANTIGRAVITY_PROMO
        await repo.set_state(ProviderKey.ANTIGRAVITY, "acct-1", program, ProviderActivationState.ACTIVATED)
        assert len(await repo.list()) == 1

        assert await accounts.delete(ProviderKey.ANTIGRAVITY, "acct-1") is True
        assert await repo.list() == []

        # The cascade is the foreign key itself: a fresh activation under a
        # deleted account is refused by the store.
        with pytest.raises(AccountProviderError):
            await repo.set_state(ProviderKey.ANTIGRAVITY, "acct-1", program, ProviderActivationState.PENDING)


@pytest.mark.asyncio
async def test_dangling_activation_insert_is_refused_by_the_foreign_key(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_account(session, encryptor, ProviderKey.ANTIGRAVITY, "acct-1")
        session.add(
            ProviderActivation(
                provider_key=ProviderKey.ANTIGRAVITY.value,
                account_key="missing-account",
                program=ActivationProgram.ANTIGRAVITY_PROMO.value,
                state=ProviderActivationState.PENDING.value,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()


@pytest.mark.asyncio
async def test_undeclared_stored_activation_state_fails_closed(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_account(session, encryptor, ProviderKey.ANTIGRAVITY, "acct-1")
        repo = _repository(session)
        program = ActivationProgram.ANTIGRAVITY_PROMO
        await repo.set_state(ProviderKey.ANTIGRAVITY, "acct-1", program, ProviderActivationState.ACTIVATED)
        await session.execute(text("UPDATE provider_activations SET state = 'archived'"))
        await session.commit()

        with pytest.raises(AccountProviderError) as get_error:
            await repo.get(ProviderKey.ANTIGRAVITY, "acct-1", program)
        assert "archived" in str(get_error.value)
        with pytest.raises(AccountProviderError):
            await repo.list()
        row = await session.get(ProviderActivation, (ProviderKey.ANTIGRAVITY.value, "acct-1", program.value))
        assert row is not None
        with pytest.raises(AccountProviderError):
            repo.to_state(row)
