"""Unit coverage for the Cursor account onboarding service.

Focus: the exchange-prove-persist contract over real repository plumbing --
one exchange and one usage proof per call, persistence only after both
succeed, preservation of the user API key as the durable exchange credential, the
operator-supplied account key with no invented identity subject, the safe
numeric-only usage projection, and safe behavior on every failure path.
The client functions are replaced at the module seam; no network runs.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.modules.account_providers.cursor as cursor_onboarding
from app.core.clients.cursor import (
    CursorClientError,
    CursorExchangeResult,
    CursorPlanUsage,
    CursorSpendLimitUsage,
    CursorUsageSnapshot,
)
from app.core.crypto import TokenEncryptor
from app.db.models import Base, ProviderAccount
from app.modules.account_providers.cursor import (
    CursorAccountOnboardingService,
    CursorPlanUsageFacts,
    CursorSpendLimitUsageFacts,
)
from app.modules.account_providers.descriptors import CURSOR_PROVIDER
from app.modules.account_providers.errors import InvalidAccountIdentityError, ProviderStateTransitionError
from app.modules.account_providers.onboarding import (
    IncompleteProviderAccountCredentialsError,
    ProviderAccountOnboardingService,
    ProviderAccountSnapshot,
)
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.states import ProviderAccountState

pytestmark = pytest.mark.unit

SECRET_API_KEY = "crsr_unit_test_secret_key_value"
SECRET_ACCESS_TOKEN = "unit-exchanged-access-token-secret"
ACCOUNT_KEY = "operator-chosen-cursor-key"
UPSTREAM_DISPLAY_MESSAGE = "upstream says rotate your key now"
UPSTREAM_LIMIT_TYPE = "pooled_limit_block"


class _FakeCursorClient:
    """Deterministic stand-in for the two Cursor client entry points."""

    def __init__(self) -> None:
        self.exchange_kwargs: list[dict[str, Any]] = []
        self.usage_kwargs: list[dict[str, Any]] = []
        self.exchange_results: list[Any] = []
        self.usage_results: list[Any] = []

    async def exchange_user_api_key(self, api_key: str, **kwargs: Any) -> CursorExchangeResult:
        self.exchange_kwargs.append({"api_key": api_key, **kwargs})
        if self.exchange_results:
            item = self.exchange_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return CursorExchangeResult(access_token=SECRET_ACCESS_TOKEN)

    async def fetch_current_period_usage(self, access_token: str, **kwargs: Any) -> CursorUsageSnapshot:
        self.usage_kwargs.append({"access_token": access_token, **kwargs})
        if self.usage_results:
            item = self.usage_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return _usage_snapshot()


def _usage_snapshot(
    *,
    display_message: str | None = UPSTREAM_DISPLAY_MESSAGE,
    limit_type: str | None = UPSTREAM_LIMIT_TYPE,
) -> CursorUsageSnapshot:
    return CursorUsageSnapshot(
        billing_cycle_start_ms=1_700_000_000_000,
        billing_cycle_end_ms=1_700_259_200_000,
        plan_usage=CursorPlanUsage(
            totalSpend=1500,
            includedSpend=2000,
            bonusSpend=100,
            remaining=500,
            limit=2000,
            autoPercentUsed=25.0,
            apiPercentUsed=50.0,
            totalPercentUsed=75.0,
        ),
        spend_limit_usage=CursorSpendLimitUsage(
            totalSpend=1500,
            pooledLimit=5000,
            pooledUsed=1500,
            pooledRemaining=3500,
            individualLimit=1000,
            individualUsed=200,
            individualRemaining=800,
            limitType=limit_type,
        ),
        enabled=True,
        display_message=display_message,
    )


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
def fake_client(monkeypatch: pytest.MonkeyPatch) -> _FakeCursorClient:
    fake = _FakeCursorClient()
    monkeypatch.setattr(cursor_onboarding, "exchange_user_api_key", fake.exchange_user_api_key)
    monkeypatch.setattr(cursor_onboarding, "fetch_current_period_usage", fake.fetch_current_period_usage)
    return fake


@pytest.fixture
def service(repository: ProviderAccountRepository) -> CursorAccountOnboardingService:
    return CursorAccountOnboardingService(ProviderAccountOnboardingService(repository))


async def _stored_cursor_rows(session: AsyncSession) -> list[ProviderAccount]:
    result = await session.execute(select(ProviderAccount).where(ProviderAccount.provider_key == "cursor"))
    return list(result.scalars().all())


async def _stored_row_count(session: AsyncSession) -> int:
    return (await session.execute(select(func.count()).select_from(ProviderAccount))).scalar_one()


# ------------------------------------------------------- exchange-prove-persist


@pytest.mark.asyncio
async def test_onboards_once_with_usage_proof_and_no_refresh(
    session: AsyncSession,
    repository: ProviderAccountRepository,
    encryptor: TokenEncryptor,
    fake_client: _FakeCursorClient,
    service: CursorAccountOnboardingService,
):
    result = await service.onboard_account(api_key=SECRET_API_KEY, account_key=ACCOUNT_KEY)

    # Exactly one exchange and one usage proof per call, on the opted-in
    # direct-egress path (shared pooled session).
    assert fake_client.exchange_kwargs == [{"api_key": SECRET_API_KEY, "allow_direct_egress": True}]
    assert fake_client.usage_kwargs == [{"access_token": SECRET_ACCESS_TOKEN, "allow_direct_egress": True}]

    assert result.created is True
    assert result.previous_state is None
    assert result.state is ProviderAccountState.ACTIVE
    assert result.account_key == ACCOUNT_KEY

    rows = await _stored_cursor_rows(session)
    assert len(rows) == 1
    row = rows[0]
    assert row.account_key == ACCOUNT_KEY
    assert row.identity_subject is None
    assert row.refresh_token_encrypted is not None
    assert row.id_token_encrypted is None
    assert encryptor.decrypt(row.access_token_encrypted) == SECRET_ACCESS_TOKEN
    assert encryptor.decrypt(row.refresh_token_encrypted) == SECRET_API_KEY
    credentials = repository.decrypt_credentials(rows[0])
    assert credentials.refresh_token == SECRET_API_KEY
    assert credentials.access_token == SECRET_ACCESS_TOKEN

    rendered = repr(result) + str(result)
    assert SECRET_API_KEY not in rendered
    assert SECRET_ACCESS_TOKEN not in rendered


@pytest.mark.asyncio
async def test_usage_facts_are_numeric_safe_only(
    fake_client: _FakeCursorClient, service: CursorAccountOnboardingService
):
    result = await service.onboard_account(api_key=SECRET_API_KEY, account_key=ACCOUNT_KEY)

    usage = result.usage
    assert usage.billing_cycle_start_ms == 1_700_000_000_000
    assert usage.billing_cycle_end_ms == 1_700_259_200_000
    assert usage.enabled is True
    assert usage.plan_usage == CursorPlanUsageFacts(
        total_spend_cents=1500,
        included_spend_cents=2000,
        bonus_spend_cents=100,
        remaining_cents=500,
        limit_cents=2000,
        auto_percent_used=25.0,
        api_percent_used=50.0,
        total_percent_used=75.0,
    )
    assert usage.spend_limit_usage == CursorSpendLimitUsageFacts(
        total_spend_cents=1500,
        pooled_limit_cents=5000,
        pooled_used_cents=1500,
        pooled_remaining_cents=3500,
        individual_limit_cents=1000,
        individual_used_cents=200,
        individual_remaining_cents=800,
    )
    # Upstream-controlled text never survives the projection.
    rendered = repr(usage) + str(usage)
    assert UPSTREAM_DISPLAY_MESSAGE not in rendered
    assert UPSTREAM_LIMIT_TYPE not in rendered


@pytest.mark.asyncio
async def test_missing_spend_limit_block_stays_absent(
    fake_client: _FakeCursorClient, service: CursorAccountOnboardingService
):
    fake_client.usage_results.append(
        CursorUsageSnapshot(
            billing_cycle_start_ms=None,
            billing_cycle_end_ms=None,
            plan_usage=CursorPlanUsage(totalSpend=10),
            spend_limit_usage=None,
            enabled=None,
            display_message=None,
        )
    )
    result = await service.onboard_account(api_key=SECRET_API_KEY, account_key=ACCOUNT_KEY)
    assert result.usage.spend_limit_usage is None
    assert result.usage.enabled is None
    assert result.usage.plan_usage.total_spend_cents == 10


# ----------------------------------------------------------------- failures


@pytest.mark.asyncio
async def test_exchange_failure_propagates_and_writes_nothing(
    session: AsyncSession, fake_client: _FakeCursorClient, service: CursorAccountOnboardingService
):
    fake_client.exchange_results.append(CursorClientError("http_401", "Cursor API key exchange failed (401)", 401))

    with pytest.raises(CursorClientError) as exc_info:
        await service.onboard_account(api_key=SECRET_API_KEY, account_key=ACCOUNT_KEY)

    assert exc_info.value.message == "Cursor API key exchange failed (401)"
    assert len(fake_client.exchange_kwargs) == 1  # no retry
    assert fake_client.usage_kwargs == []
    assert await _stored_row_count(session) == 0


@pytest.mark.asyncio
async def test_usage_failure_propagates_and_writes_nothing(
    session: AsyncSession, fake_client: _FakeCursorClient, service: CursorAccountOnboardingService
):
    fake_client.usage_results.append(CursorClientError("http_500", "Cursor usage fetch failed (500)", 500))

    with pytest.raises(CursorClientError):
        await service.onboard_account(api_key=SECRET_API_KEY, account_key=ACCOUNT_KEY)

    assert len(fake_client.exchange_kwargs) == 1
    assert len(fake_client.usage_kwargs) == 1
    assert await _stored_row_count(session) == 0


@pytest.mark.asyncio
async def test_blank_inputs_fail_before_any_upstream_call(
    session: AsyncSession, fake_client: _FakeCursorClient, service: CursorAccountOnboardingService
):
    with pytest.raises(IncompleteProviderAccountCredentialsError) as api_key_error:
        await service.onboard_account(api_key="   ", account_key=ACCOUNT_KEY)
    assert api_key_error.value.role == "api key"
    assert SECRET_API_KEY not in str(api_key_error.value)

    with pytest.raises(InvalidAccountIdentityError):
        await service.onboard_account(api_key=SECRET_API_KEY, account_key="  ")

    assert fake_client.exchange_kwargs == []
    assert fake_client.usage_kwargs == []
    assert await _stored_row_count(session) == 0


# ------------------------------------------------------- reimport and lifecycle


@pytest.mark.asyncio
async def test_reimport_updates_one_record_and_reports_previous_state(
    session: AsyncSession,
    repository: ProviderAccountRepository,
    encryptor: TokenEncryptor,
    fake_client: _FakeCursorClient,
    service: CursorAccountOnboardingService,
):
    first = await service.onboard_account(api_key=SECRET_API_KEY, account_key=ACCOUNT_KEY)
    assert first.created is True

    rotated_token = "unit-rotated-access-token-secret"
    fake_client.exchange_results.append(CursorExchangeResult(access_token=rotated_token))
    second = await service.onboard_account(api_key=SECRET_API_KEY, account_key=ACCOUNT_KEY)

    assert second.created is False
    assert second.previous_state is ProviderAccountState.ACTIVE
    rows = await _stored_cursor_rows(session)
    assert len(rows) == 1
    assert encryptor.decrypt(rows[0].access_token_encrypted) == rotated_token
    assert rows[0].refresh_token_encrypted is not None
    assert encryptor.decrypt(rows[0].refresh_token_encrypted) == SECRET_API_KEY


@pytest.mark.asyncio
async def test_banned_record_refuses_import_and_keeps_credentials(
    session: AsyncSession,
    repository: ProviderAccountRepository,
    encryptor: TokenEncryptor,
    fake_client: _FakeCursorClient,
    service: CursorAccountOnboardingService,
):
    cursor_descriptor = CURSOR_PROVIDER
    await repository.upsert(
        ProviderAccountSnapshot(provider=cursor_descriptor, account_key=ACCOUNT_KEY, state=ProviderAccountState.BANNED),
        access_token="banned-stored-access-token",
        refresh_token=None,
    )

    with pytest.raises(ProviderStateTransitionError):
        await service.onboard_account(api_key=SECRET_API_KEY, account_key=ACCOUNT_KEY)

    rows = await _stored_cursor_rows(session)
    assert len(rows) == 1
    assert encryptor.decrypt(rows[0].access_token_encrypted) == "banned-stored-access-token"
    # The refusal happened at the store seam; the upstream exchange still ran.
    assert len(fake_client.exchange_kwargs) == 1
