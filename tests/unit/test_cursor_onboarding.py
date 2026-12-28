from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet

from app.core.clients import cursor
from app.core.crypto import TokenEncryptor
from app.db.session import SessionLocal
from app.modules.account_providers.cursor import CursorAccountOnboardingService, CursorPlanFacts, CursorSpendLimitFacts
from app.modules.account_providers.errors import InvalidAccountIdentityError, ProviderStateTransitionError
from app.modules.account_providers.onboarding import (
    IncompleteProviderAccountCredentialsError,
)
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.states import ProviderAccountState

pytestmark = pytest.mark.unit
KEY = "  opaque/key  "
API_KEY = "synthetic-api-secret"
TOKEN = "synthetic-access-secret"
TEXT = "untrusted-provider-text"


@pytest.fixture
async def repository(db_setup: bool) -> AsyncIterator[ProviderAccountRepository]:
    async with SessionLocal() as session:
        yield ProviderAccountRepository(session, TokenEncryptor(key=Fernet.generate_key()))


@pytest.fixture
def service(repository: ProviderAccountRepository) -> CursorAccountOnboardingService:
    return CursorAccountOnboardingService(repository)


@pytest.fixture
def upstream(monkeypatch: pytest.MonkeyPatch) -> tuple[AsyncMock, AsyncMock]:
    exchange = AsyncMock(return_value=cursor.CursorExchangeResult(TOKEN))
    proof = AsyncMock(
        return_value=cursor.CursorUsageSnapshot(
            plan_usage=cursor.CursorPlanUsage(
                total_spend=1,
                included_spend=2,
                bonus_spend=3,
                remaining=4,
                limit=5,
                remaining_bonus=True,
                bonus_tooltip=TEXT,
                auto_percent_used=6.0,
                api_percent_used=7.0,
                total_percent_used=8.0,
            ),
            spend_limit_usage=cursor.CursorSpendLimitUsage(
                total_spend=9,
                pooled_limit=10,
                pooled_used=11,
                pooled_remaining=12,
                individual_limit=13,
                individual_used=14,
                individual_remaining=15,
                limit_type=TEXT,
            ),
            billing_cycle_start_ms=100,
            billing_cycle_end_ms=200,
            enabled=True,
            display_message=TEXT,
            display_threshold=999,
            auto_model_selected_display_message=TEXT,
            named_model_selected_display_message=TEXT,
        )
    )
    monkeypatch.setattr(cursor, "fetch_user", AsyncMock(return_value=cursor.CursorUser(42, "owner@example.org")))
    monkeypatch.setattr(cursor, "exchange_user_api_key", exchange)
    monkeypatch.setattr(cursor, "fetch_current_period_usage", proof)
    monkeypatch.setattr(cursor, "list_cursor_models", AsyncMock(return_value=("code-small",)))
    return exchange, proof


async def test_proof_and_safe_projection(
    service: CursorAccountOnboardingService,
    repository: ProviderAccountRepository,
    upstream: tuple[AsyncMock, AsyncMock],
) -> None:
    result = await service.onboard_account(api_key=API_KEY, account_key=KEY)
    upstream[0].assert_awaited_once_with(api_key=API_KEY, allow_direct_egress=True)
    upstream[1].assert_awaited_once_with(access_token=TOKEN, allow_direct_egress=True)
    assert result.account.created and result.account.previous_state is None
    assert result.account.snapshot.state is ProviderAccountState.ACTIVE
    assert result.account.snapshot.account_key == KEY
    usage = result.usage
    assert (usage.billing_cycle_start_ms, usage.billing_cycle_end_ms, usage.enabled) == (100, 200, True)
    assert usage.plan_usage == CursorPlanFacts(1, 2, 3, 4, 5, True, 6.0, 7.0, 8.0)
    assert usage.spend_limit_usage == CursorSpendLimitFacts(9, 10, 11, 12, 13, 14, 15)
    assert not hasattr(usage, "display_threshold")
    assert all(value not in repr(result) for value in (API_KEY, TOKEN, TEXT))
    (row,) = await repository.list("cursor")
    assert row.account_key == KEY and row.identity_subject == "cursor:user:42"
    assert row.refresh_token_encrypted is None and row.id_token_encrypted is None
    credentials = repository.decrypt_credentials(row)
    assert credentials.access_token == TOKEN and credentials.refresh_token is None


@pytest.mark.parametrize(
    ("api_key", "account_key", "error"),
    [(" \t", KEY, IncompleteProviderAccountCredentialsError), (API_KEY, "\n", InvalidAccountIdentityError)],
)
async def test_blank(
    api_key: str,
    account_key: str,
    error: type[Exception],
    service: CursorAccountOnboardingService,
    upstream: tuple[AsyncMock, AsyncMock],
    repository: ProviderAccountRepository,
) -> None:
    with pytest.raises(error):
        await service.onboard_account(api_key=api_key, account_key=account_key)
    for call in upstream:
        call.assert_not_awaited()
    assert not await repository.list()


@pytest.mark.parametrize("stage", [0, 1])
async def test_failed_reimport_keeps_grant(
    stage: int,
    service: CursorAccountOnboardingService,
    upstream: tuple[AsyncMock, AsyncMock],
    repository: ProviderAccountRepository,
) -> None:
    await service.onboard_account(api_key=API_KEY, account_key=KEY)
    (row,) = await repository.list()
    before = row.access_token_encrypted, row.updated_at
    for call in upstream:
        call.reset_mock()
    upstream[0].return_value = cursor.CursorExchangeResult("new-grant")
    upstream[stage].side_effect = cursor.CursorClientError("unavailable", "Cursor unavailable")
    with pytest.raises(cursor.CursorClientError):
        await service.onboard_account(api_key=API_KEY, account_key=KEY)
    assert [call.await_count for call in upstream] == [1, stage]
    (row,) = await repository.list()
    assert (row.access_token_encrypted, row.updated_at) == before


@pytest.mark.parametrize(
    "state", [ProviderAccountState.PAUSED, ProviderAccountState.REAUTH_REQUIRED, ProviderAccountState.BANNED]
)
async def test_reimport_lifecycle(
    state: ProviderAccountState,
    service: CursorAccountOnboardingService,
    upstream: tuple[AsyncMock, AsyncMock],
    repository: ProviderAccountRepository,
) -> None:
    await service.onboard_account(api_key=API_KEY, account_key=KEY)
    await repository.set_state("cursor", KEY, state)
    upstream[0].return_value = cursor.CursorExchangeResult("new-grant")
    upstream[1].return_value = cursor.CursorUsageSnapshot(plan_usage=cursor.CursorPlanUsage())
    if state is ProviderAccountState.BANNED:
        with pytest.raises(ProviderStateTransitionError):
            await service.onboard_account(api_key=API_KEY, account_key=KEY)
        (row,) = await repository.list()
        assert row.state == "banned" and repository.decrypt_credentials(row).access_token == TOKEN
    else:
        result = await service.onboard_account(api_key=API_KEY, account_key=KEY)
        assert not result.account.created and result.account.previous_state is state
        assert result.usage.spend_limit_usage is None
        (row,) = await repository.list()
        assert row.state == ("paused" if state is ProviderAccountState.PAUSED else "active")
        assert repository.decrypt_credentials(row).access_token == "new-grant"
    assert [call.await_count for call in upstream] == [2, 2]
