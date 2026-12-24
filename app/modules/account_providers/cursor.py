from dataclasses import dataclass

from app.core.clients import cursor
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.errors import InvalidAccountIdentityError
from app.modules.account_providers.onboarding import (
    IncompleteProviderAccountCredentialsError,
    OnboardedProviderAccount,
    ProviderAccountImport,
    ProviderAccountOnboardingService,
)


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


class CursorAccountOnboardingService:
    def __init__(self, onboarding: ProviderAccountOnboardingService) -> None:
        self._onboarding = onboarding

    async def onboard_account(self, *, api_key: str, account_key: str) -> CursorOnboardingResult:
        if not account_key.strip():
            raise InvalidAccountIdentityError(ProviderKey.CURSOR.value)
        if not api_key.strip():
            raise IncompleteProviderAccountCredentialsError(ProviderKey.CURSOR.value, "API key")
        exchange = await cursor.exchange_user_api_key(api_key=api_key, allow_direct_egress=True)
        snapshot = await cursor.fetch_current_period_usage(access_token=exchange.access_token, allow_direct_egress=True)
        usage = CursorUsageFacts.from_snapshot(snapshot)
        account = await self._onboarding.onboard_account(
            ProviderAccountImport(
                provider_key=ProviderKey.CURSOR,
                account_key=account_key,
                access_token=exchange.access_token,
                refresh_token=None,
                identity_subject=None,
            )
        )
        return CursorOnboardingResult(account=account, usage=usage)
