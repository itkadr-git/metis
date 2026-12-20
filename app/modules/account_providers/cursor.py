"""Operator onboarding of Cursor accounts into the provider account store.

Wires the isolated Cursor auth/usage client (`app.core.clients.cursor`) and
the existing `ProviderAccountOnboardingService` into one operator-facing
increment: the operator supplies a Cursor user API key (`crsr_...`) and a
stable, operator-chosen opaque account key, and one call

1. exchanges the API key exactly once (`exchange_user_api_key` -- no retry,
   mirroring the client's own single-shot discipline),
2. proves the exchanged access token works by fetching the current-period
   usage (`fetch_current_period_usage`), and
3. only then persists the credentials through the encrypted onboarding
   path, storing the exchanged short-lived access token and -- per the
   Cursor credential profile -- no refresh token (`refresh_token=None`:
   the exchange mints none, the descriptor declares the optional profile).

Identity discipline: the account key is exactly the opaque identifier the
operator supplied -- it is never derived from the API key, the access token
or the usage snapshot -- and no identity subject is invented: the exchange
yields no verifiable upstream subject, so `identity_subject` stays absent
and the store's duplicate-subject machinery stays out of the flow.

Usage exposure: the fetched snapshot is projected onto typed, numeric-safe
facts (billing-cycle bounds, plan amounts and percents, spend-limit amounts,
`enabled`). Upstream text fields (`displayMessage`, `limitType`) and any raw
payload never reach the result, so nothing upstream-controlled beyond
declared numbers can enter a response.

Credential discipline: the API key and the access token exist only as
in-flight arguments -- never logged, never audited, never echoed; failures
surface through the client's fixed credential-safe messages.

This surface stays out of request routing, account selection and serving:
Cursor request serving is deliberately unimplemented (upstream account
limits are a documented risk), and no route here serves a model request.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from app.core.clients.cursor import (
    CursorUsageSnapshot,
    exchange_user_api_key,
    fetch_current_period_usage,
)
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.errors import InvalidAccountIdentityError
from app.modules.account_providers.onboarding import (
    IncompleteProviderAccountCredentialsError,
    ProviderAccountImport,
    ProviderAccountOnboardingService,
)
from app.modules.account_providers.states import ProviderAccountState

# Provider identity this surface onboards for; the flow always talks to
# Cursor, so the provider key is fixed and never taken from a request.
_CURSOR_PROVIDER_KEY: Final[str] = ProviderKey.CURSOR.value


@dataclass(frozen=True, slots=True)
class CursorPlanUsageFacts:
    """Safe public plan-usage facts (amounts in cents, percents as given)."""

    total_spend_cents: int | None = None
    included_spend_cents: int | None = None
    bonus_spend_cents: int | None = None
    remaining_cents: int | None = None
    limit_cents: int | None = None
    auto_percent_used: float | None = None
    api_percent_used: float | None = None
    total_percent_used: float | None = None


@dataclass(frozen=True, slots=True)
class CursorSpendLimitUsageFacts:
    """Safe public spend-limit facts (amounts in cents)."""

    total_spend_cents: int | None = None
    pooled_limit_cents: int | None = None
    pooled_used_cents: int | None = None
    pooled_remaining_cents: int | None = None
    individual_limit_cents: int | None = None
    individual_used_cents: int | None = None
    individual_remaining_cents: int | None = None


@dataclass(frozen=True, slots=True)
class CursorAccountUsageFacts:
    """Safe public projection of the fetched current-period usage.

    Billing-cycle bounds are the upstream unix milliseconds. Upstream text
    (`displayMessage`, `limitType`) and the raw payload are dropped here and
    can never reach an API response.
    """

    billing_cycle_start_ms: int | None
    billing_cycle_end_ms: int | None
    enabled: bool | None
    plan_usage: CursorPlanUsageFacts
    spend_limit_usage: CursorSpendLimitUsageFacts | None


@dataclass(frozen=True, slots=True)
class CursorAccountOnboardingResult:
    """Outcome of one operator onboarding call, in domain terms.

    Carries the stored identity/lifecycle facts plus the safe usage proof.
    No field ever carries the API key, the access token, or upstream text.
    """

    account_key: str
    state: ProviderAccountState
    created: bool
    previous_state: ProviderAccountState | None
    usage: CursorAccountUsageFacts


def _usage_facts(snapshot: CursorUsageSnapshot) -> CursorAccountUsageFacts:
    """Project the client snapshot onto the declared-safe facts only."""

    plan = snapshot.plan_usage
    spend = snapshot.spend_limit_usage
    return CursorAccountUsageFacts(
        billing_cycle_start_ms=snapshot.billing_cycle_start_ms,
        billing_cycle_end_ms=snapshot.billing_cycle_end_ms,
        enabled=snapshot.enabled,
        plan_usage=CursorPlanUsageFacts(
            total_spend_cents=plan.total_spend_cents,
            included_spend_cents=plan.included_spend_cents,
            bonus_spend_cents=plan.bonus_spend_cents,
            remaining_cents=plan.remaining_cents,
            limit_cents=plan.limit_cents,
            auto_percent_used=plan.auto_percent_used,
            api_percent_used=plan.api_percent_used,
            total_percent_used=plan.total_percent_used,
        ),
        spend_limit_usage=(
            None
            if spend is None
            else CursorSpendLimitUsageFacts(
                total_spend_cents=spend.total_spend_cents,
                pooled_limit_cents=spend.pooled_limit_cents,
                pooled_used_cents=spend.pooled_used_cents,
                pooled_remaining_cents=spend.pooled_remaining_cents,
                individual_limit_cents=spend.individual_limit_cents,
                individual_used_cents=spend.individual_used_cents,
                individual_remaining_cents=spend.individual_remaining_cents,
            )
        ),
    )


class CursorAccountOnboardingService:
    """Exchange-prove-persist onboarding of Cursor accounts.

    One upstream exchange and one usage proof per call; persistence happens
    only after both succeed, through the encrypted onboarding path, so a
    failed proof leaves the store untouched.
    """

    def __init__(self, onboarding: ProviderAccountOnboardingService) -> None:
        self._onboarding = onboarding

    async def onboard_account(self, *, api_key: str, account_key: str) -> CursorAccountOnboardingResult:
        """Onboard one Cursor account from an operator user API key.

        Validates the inputs fail-fast, exchanges the API key exactly once,
        proves access through the usage endpoint, and persists the exchanged
        access token without a refresh token under the operator-supplied
        account key. Client failures (`CursorClientError`) and framework
        refusals (`AccountProviderError`) propagate untouched: both are safe
        by contract and leave the store unchanged.
        """

        if not api_key.strip():
            raise IncompleteProviderAccountCredentialsError(_CURSOR_PROVIDER_KEY, "api key")
        if not account_key.strip():
            raise InvalidAccountIdentityError(_CURSOR_PROVIDER_KEY)
        exchanged = await exchange_user_api_key(api_key, allow_direct_egress=True)
        snapshot = await fetch_current_period_usage(exchanged.access_token, allow_direct_egress=True)
        onboarded = await self._onboarding.onboard_account(
            ProviderAccountImport(
                provider_key=_CURSOR_PROVIDER_KEY,
                account_key=account_key,
                # The exchange mints a short-lived access token and no refresh
                # token; the Cursor descriptor declares the optional profile,
                # so the import legitimately carries none.
                access_token=exchanged.access_token,
                refresh_token=None,
                id_token=None,
                # The exchange yields no verifiable upstream subject; the
                # operator-supplied account key is the whole identity.
                identity_subject=None,
            )
        )
        return CursorAccountOnboardingResult(
            account_key=onboarded.snapshot.account_key,
            state=onboarded.snapshot.state,
            created=onboarded.created,
            previous_state=onboarded.previous_state,
            usage=_usage_facts(snapshot),
        )


__all__ = [
    "CursorAccountOnboardingResult",
    "CursorAccountOnboardingService",
    "CursorAccountUsageFacts",
    "CursorPlanUsageFacts",
    "CursorSpendLimitUsageFacts",
]
