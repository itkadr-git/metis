from collections.abc import Callable
from dataclasses import dataclass

from app.core.clients import cursor
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.errors import CursorIdentityConflictError, InvalidAccountIdentityError
from app.modules.account_providers.onboarding import (
    IncompleteProviderAccountCredentialsError,
    OnboardedProviderAccount,
    ProviderAccountImport,
    ProviderAccountOnboardingService,
)
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.schemas import CursorSourceSetup
from app.modules.model_sources.cursor_catalog import save_cursor_catalog


@dataclass(frozen=True, slots=True)
class CursorPlanFacts:
    total_spend: int | None
    included_spend: int | None
    bonus_spend: int | None
    remaining: int | None
    limit: int | None
    remaining_bonus: bool | None
    auto_percent_used: float | None
    api_percent_used: float | None
    total_percent_used: float | None


@dataclass(frozen=True, slots=True)
class CursorSpendLimitFacts:
    total_spend: int | None
    pooled_limit: int | None
    pooled_used: int | None
    pooled_remaining: int | None
    individual_limit: int | None
    individual_used: int | None
    individual_remaining: int | None


@dataclass(frozen=True, slots=True)
class CursorUsageFacts:
    billing_cycle_start_ms: int | None
    billing_cycle_end_ms: int | None
    enabled: bool | None
    plan_usage: CursorPlanFacts
    spend_limit_usage: CursorSpendLimitFacts | None

    @classmethod
    def from_snapshot(cls, snapshot: cursor.CursorUsageSnapshot) -> "CursorUsageFacts":
        plan = snapshot.plan_usage
        spend = snapshot.spend_limit_usage
        return cls(
            billing_cycle_start_ms=snapshot.billing_cycle_start_ms,
            billing_cycle_end_ms=snapshot.billing_cycle_end_ms,
            enabled=snapshot.enabled,
            plan_usage=CursorPlanFacts(
                total_spend=plan.total_spend,
                included_spend=plan.included_spend,
                bonus_spend=plan.bonus_spend,
                remaining=plan.remaining,
                limit=plan.limit,
                remaining_bonus=plan.remaining_bonus,
                auto_percent_used=plan.auto_percent_used,
                api_percent_used=plan.api_percent_used,
                total_percent_used=plan.total_percent_used,
            ),
            spend_limit_usage=None
            if spend is None
            else CursorSpendLimitFacts(
                total_spend=spend.total_spend,
                pooled_limit=spend.pooled_limit,
                pooled_used=spend.pooled_used,
                pooled_remaining=spend.pooled_remaining,
                individual_limit=spend.individual_limit,
                individual_used=spend.individual_used,
                individual_remaining=spend.individual_remaining,
            ),
        )


@dataclass(frozen=True, slots=True)
class CursorOnboardingResult:
    account: OnboardedProviderAccount
    usage: CursorUsageFacts
    setup: CursorSourceSetup


_SUBJECT_PREFIX = "cursor:user:"
_ACCOUNT_PREFIX = "cursor-user-"


class CursorAccountOnboardingService:
    def __init__(self, repository: ProviderAccountRepository) -> None:
        self._repository = repository
        self._onboarding = ProviderAccountOnboardingService(repository)

    async def guard_manual_import(self, account_key: str, subject: str | None) -> None:
        if account_key.startswith(_ACCOUNT_PREFIX) or (subject or "").startswith(_SUBJECT_PREFIX):
            raise CursorIdentityConflictError()
        rows = await self._repository.lock_accounts_for_import(ProviderKey.CURSOR)
        if any(
            row.account_key == account_key and (row.identity_subject or "").startswith(_SUBJECT_PREFIX) for row in rows
        ):
            raise CursorIdentityConflictError()

    async def _resolve_key(self, user_id: int, subject: str, requested: str | None) -> str:
        rows = await self._repository.lock_accounts_for_import(ProviderKey.CURSOR)
        matches = [row.account_key for row in rows if row.identity_subject == subject]
        if matches:
            if len(matches) != 1 or (requested is not None and requested != matches[0]):
                raise CursorIdentityConflictError()
            return matches[0]
        key = requested if requested is not None else f"{_ACCOUNT_PREFIX}{user_id}"
        if requested is not None and requested.startswith(_ACCOUNT_PREFIX):
            raise CursorIdentityConflictError()
        for row in rows:
            if row.account_key == key or (
                requested is None and not (row.identity_subject or "").startswith(_SUBJECT_PREFIX)
            ):
                raise CursorIdentityConflictError()
        return key

    async def onboard_account(
        self,
        *,
        api_key: str,
        account_key: str | None = None,
        before_write: Callable[[], None] | None = None,
    ) -> CursorOnboardingResult:
        if not api_key.strip():
            raise IncompleteProviderAccountCredentialsError(ProviderKey.CURSOR.value, "API key")
        if account_key is not None and (not account_key.strip() or api_key in account_key):
            raise InvalidAccountIdentityError(ProviderKey.CURSOR.value)
        owner = await cursor.fetch_user(api_key=api_key, allow_direct_egress=True)
        exchange = await cursor.exchange_user_api_key(api_key=api_key, allow_direct_egress=True)
        snapshot = await cursor.fetch_current_period_usage(access_token=exchange.access_token, allow_direct_egress=True)
        usage = CursorUsageFacts.from_snapshot(snapshot)
        try:
            models = await cursor.list_cursor_models(api_key=api_key, allow_direct_egress=True)
        except cursor.CursorClientError:
            models = ()
        if not models or any(exchange.access_token.lower() in model.lower() for model in models):
            raise cursor.CursorClientError("cursor_catalog_unavailable", "Cursor model catalog is unavailable")
        subject = f"{_SUBJECT_PREFIX}{owner.user_id}"
        async with self._repository.import_transaction() as session:
            key = await self._resolve_key(owner.user_id, subject, account_key)
            if before_write is not None:
                before_write()
            account = await self._onboarding.onboard_account(
                ProviderAccountImport(
                    provider_key=ProviderKey.CURSOR,
                    account_key=key,
                    access_token=exchange.access_token,
                    email=owner.email,
                    identity_subject=subject,
                ),
                commit=False,
            )
            setup = await save_cursor_catalog(session, account, models)
        return CursorOnboardingResult(account=account, usage=usage, setup=setup)
