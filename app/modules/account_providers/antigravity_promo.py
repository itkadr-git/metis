"""Operator-assisted Antigravity promo activation: a two-factor, store-only workflow.

The promo (`ActivationProgram.ANTIGRAVITY_PROMO`) is purchased by a human in
Google's official UI; this module is the narrow store-side workflow around
that human step. It never automates a browser, never calls a payments or
redemption endpoint, and never stores checkout material -- no cookies, no
payment artifacts, no raw upstream payloads. The only external reference it
hands out is the official Google One plans URL.

The workflow is deliberately two-factor and fail-closed:

1. `start` moves the promo record to `pending` through
   `ProviderActivationRepository` and returns exactly one fact: the official
   `https://one.google.com/about/google-ai-plans/` URL. Nothing upstream is
   called, so starting a redemption has no upstream side effect.
2. `complete` requires an explicit typed operator confirmation of this
   specific promo on the same stored account (`AntigravityPromoConfirmation`)
   -- a confirmation naming another program, another account, or no operator
   at all is a typed refusal -- and then re-probes the account through the
   injected probe seam (by default `probe_antigravity_account`) for the
   effective Antigravity entitlement: a confirmed eligibility verdict plus a
   non-empty model catalog. Only both facts -- operator-confirmed membership
   and probe-proven entitlement -- move the record to `activated`.
3. Membership confirmed by the operator while the entitlement has not yet
   appeared upstream keeps the record `pending` without re-redemption: no
   new plans URL is issued, no `failed` state is written, and the operator
   simply completes again later once the entitlement shows up.
4. A missing or mismatched confirmation and an unproven entitlement are
   typed refusals: no activation state changes on any refusal path, and no
   outcome or error carries credential material -- the decrypted tokens
   exist only inside the probe call arguments.

The promo axis stays separate from `antigravity_account_activation`
(`antigravity_activation.py`, untouched here): completing a promo never
writes the account-activation program, the lifecycle axis, or any other
provider, and an optional campaign reference is echoed on the result only --
the activation store has no column for it and nothing else is persisted.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, unique
from typing import Final

from app.core.clients.antigravity import AntigravityClientError, AntigravityEligibilityVerdict
from app.modules.account_providers.activations import ProviderActivationRepository
from app.modules.account_providers.antigravity_activation import (
    AntigravityActivationProbe,
    AntigravityActivationProbeOptions,
    probe_antigravity_account,
)
from app.modules.account_providers.descriptors import ActivationProgram, ProviderKey
from app.modules.account_providers.errors import ProviderStateTransitionError
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.states import ProviderActivationState

PROMO_PROGRAM: Final[ActivationProgram] = ActivationProgram.ANTIGRAVITY_PROMO
PROMO_PROVIDER: Final[ProviderKey] = ProviderKey.ANTIGRAVITY
GOOGLE_ONE_PLANS_URL: Final[str] = "https://one.google.com/about/google-ai-plans/"

_CAMPAIGN_REFERENCE_MAX_LENGTH: Final[int] = 256


@dataclass(frozen=True, slots=True)
class AntigravityPromoConfirmation:
    """An operator's explicit confirmation of one promo membership on one account.

    The operator names the account whose Google One membership they verified
    in the official UI and who they are; the program is pinned to
    `ANTIGRAVITY_PROMO` so a confirmation written for another program can
    never complete this one, and the service additionally refuses a
    confirmation that names a different account than the one being completed.
    The object is evidence of a human-verified purchase: it is never derived
    from an upstream response, and this module persists none of it -- only
    the activation state moves. `campaign_reference` is optional operator
    bookkeeping echoed on the result, never stored.
    """

    account_key: str
    operator: str
    campaign_reference: str | None = None
    program: ActivationProgram = ActivationProgram.ANTIGRAVITY_PROMO


@unique
class AntigravityPromoOutcome(str, Enum):
    """Typed result of one start or complete step; every non-activation is named."""

    PENDING = "pending"
    ACTIVATED = "activated"
    ALREADY_ACTIVATED = "already_activated"
    ACCOUNT_MISSING = "account_missing"
    PROMO_NOT_STARTED = "promo_not_started"
    CONFIRMATION_REFUSED = "confirmation_refused"
    ENTITLEMENT_PENDING = "entitlement_pending"
    PROBE_FAILED = "probe_failed"
    ACTIVATION_GRAPH_REFUSED = "activation_graph_refused"


@dataclass(frozen=True, slots=True)
class AntigravityPromoResult:
    """Outcome of one start or complete step, in domain terms.

    `plans_url` is set only by a `pending` start and is always the official
    Google One plans URL -- never a constructed, localized or query-signed
    variant. `campaign_reference` is echoed only for the outcomes reached
    with a valid confirmation. Evidence facts (verdict, denial reason,
    project and tier ids, catalog size) come from the probe; no field ever
    carries a credential or payment value.
    """

    outcome: AntigravityPromoOutcome
    changed: bool
    plans_url: str | None = None
    campaign_reference: str | None = None
    verdict: AntigravityEligibilityVerdict | None = None
    denial_reason: str | None = None
    project_id: str | None = None
    tier_id: str | None = None
    catalog_model_count: int = 0


class AntigravityPromoActivationService:
    """Run the operator-assisted promo workflow for one stored account.

    The service reads exactly one stored Antigravity account, writes only the
    `antigravity_promo` program through `ProviderActivationRepository`, and
    probes upstream only through the injected probe seam. It declares no
    other program: the account-activation program, the lifecycle axis and
    every other provider are untouched by construction, and a refusal never
    produces a write.
    """

    __slots__ = ("_accounts", "_activations", "_probe")

    def __init__(
        self,
        accounts: ProviderAccountRepository,
        activations: ProviderActivationRepository,
        *,
        probe: AntigravityActivationProbe = probe_antigravity_account,
    ) -> None:
        self._accounts = accounts
        self._activations = activations
        self._probe = probe

    async def start(self, account_key: str) -> AntigravityPromoResult:
        """Move the promo record to `pending` and hand out the official plans URL.

        An already-activated promo answers `already_activated` without a
        write, a pending promo is an idempotent re-issue of the same URL
        (`changed=False`), and a missing account is a typed refusal -- all
        before any state moves. Restarting from `failed` or `revoked` is the
        declared graph's decision: `set_state` enforces it, and a move the
        graph refuses is reported, not forced. No probe runs here.
        """

        current = await self._activations.get(PROMO_PROVIDER, account_key, PROMO_PROGRAM)
        if current is ProviderActivationState.ACTIVATED:
            return AntigravityPromoResult(outcome=AntigravityPromoOutcome.ALREADY_ACTIVATED, changed=False)
        row = await self._accounts.get(PROMO_PROVIDER, account_key)
        if row is None:
            return AntigravityPromoResult(outcome=AntigravityPromoOutcome.ACCOUNT_MISSING, changed=False)
        try:
            change = await self._activations.set_state(
                PROMO_PROVIDER, account_key, PROMO_PROGRAM, ProviderActivationState.PENDING
            )
        except ProviderStateTransitionError:
            return AntigravityPromoResult(outcome=AntigravityPromoOutcome.ACTIVATION_GRAPH_REFUSED, changed=False)
        return AntigravityPromoResult(
            outcome=AntigravityPromoOutcome.PENDING,
            changed=change.changed,
            plans_url=GOOGLE_ONE_PLANS_URL,
        )

    async def complete(
        self,
        account_key: str,
        confirmation: AntigravityPromoConfirmation | None = None,
        *,
        options: AntigravityActivationProbeOptions | None = None,
    ) -> AntigravityPromoResult:
        """Activate the promo on both factors, or refuse with a typed outcome.

        The explicit operator confirmation is validated first and fail-closed:
        it must pin `ANTIGRAVITY_PROMO`, name exactly the account being
        completed, and carry a non-empty operator. A promo that was never
        started (`promo_not_started`) and an already-activated promo
        (`already_activated`, no probe, no write) are answered before any
        probe. The entitlement probe runs only after both checks pass; only a
        confirmed verdict with a non-empty catalog proves the entitlement, and
        only that plus the confirmation moves the record to `activated`.
        Membership confirmed while the entitlement has not appeared keeps the
        record `pending` without re-redemption -- the typed
        `entitlement_pending` outcome carries the probe facts and no new
        plans URL, so the operator completes again later instead of buying
        twice.
        """

        if confirmation is None:
            return AntigravityPromoResult(outcome=AntigravityPromoOutcome.CONFIRMATION_REFUSED, changed=False)
        refusal = self._confirmation_refusal(account_key, confirmation)
        if refusal is not None:
            return refusal
        campaign_reference = self._normalized_campaign_reference(confirmation)
        probe_options = options if options is not None else AntigravityActivationProbeOptions()

        current = await self._activations.get(PROMO_PROVIDER, account_key, PROMO_PROGRAM)
        if current is ProviderActivationState.ACTIVATED:
            return AntigravityPromoResult(outcome=AntigravityPromoOutcome.ALREADY_ACTIVATED, changed=False)
        if current is not ProviderActivationState.PENDING:
            return AntigravityPromoResult(outcome=AntigravityPromoOutcome.PROMO_NOT_STARTED, changed=False)

        row = await self._accounts.get(PROMO_PROVIDER, account_key)
        if row is None:
            return AntigravityPromoResult(outcome=AntigravityPromoOutcome.ACCOUNT_MISSING, changed=False)
        credentials = self._accounts.decrypt_credentials(row)

        try:
            evidence = await self._probe(credentials, probe_options)
        except AntigravityClientError:
            # Client errors are credential-safe by contract; nothing here
            # adds context that could echo a token or upstream text.
            return AntigravityPromoResult(outcome=AntigravityPromoOutcome.PROBE_FAILED, changed=False)

        if evidence.verdict is not AntigravityEligibilityVerdict.CONFIRMED or not evidence.catalog_model_ids:
            # The operator-confirmed membership stands, but the effective
            # Antigravity entitlement has not appeared yet: stay pending,
            # write nothing, and never ask for a second redemption.
            return AntigravityPromoResult(
                outcome=AntigravityPromoOutcome.ENTITLEMENT_PENDING,
                changed=False,
                campaign_reference=campaign_reference,
                verdict=evidence.verdict,
                denial_reason=evidence.denial_reason,
                project_id=evidence.project_id,
                tier_id=evidence.tier_id,
                catalog_model_count=len(evidence.catalog_model_ids),
            )

        try:
            change = await self._activations.set_state(
                PROMO_PROVIDER, account_key, PROMO_PROGRAM, ProviderActivationState.ACTIVATED
            )
        except ProviderStateTransitionError:
            # Unreachable from a pending record through this repository, but
            # kept typed so a concurrent state move can never escalate into
            # an unexpected exception.
            return AntigravityPromoResult(
                outcome=AntigravityPromoOutcome.ACTIVATION_GRAPH_REFUSED,
                changed=False,
                campaign_reference=campaign_reference,
                verdict=evidence.verdict,
                denial_reason=evidence.denial_reason,
                project_id=evidence.project_id,
                tier_id=evidence.tier_id,
                catalog_model_count=len(evidence.catalog_model_ids),
            )
        return AntigravityPromoResult(
            outcome=AntigravityPromoOutcome.ACTIVATED,
            changed=change.changed,
            campaign_reference=campaign_reference,
            verdict=evidence.verdict,
            denial_reason=evidence.denial_reason,
            project_id=evidence.project_id,
            tier_id=evidence.tier_id,
            catalog_model_count=len(evidence.catalog_model_ids),
        )

    def _confirmation_refusal(
        self, account_key: str, confirmation: AntigravityPromoConfirmation | None
    ) -> AntigravityPromoResult | None:
        """The typed refusal for an absent or mismatched confirmation, else `None`.

        Nothing here reads the store or the network: a confirmation that does
        not name this promo on exactly this account with a named operator is
        refused before any probe or write.
        """

        if confirmation is None:
            return AntigravityPromoResult(outcome=AntigravityPromoOutcome.CONFIRMATION_REFUSED, changed=False)
        if confirmation.program is not PROMO_PROGRAM:
            return AntigravityPromoResult(outcome=AntigravityPromoOutcome.CONFIRMATION_REFUSED, changed=False)
        if confirmation.account_key != account_key:
            return AntigravityPromoResult(outcome=AntigravityPromoOutcome.CONFIRMATION_REFUSED, changed=False)
        if not confirmation.operator.strip():
            return AntigravityPromoResult(outcome=AntigravityPromoOutcome.CONFIRMATION_REFUSED, changed=False)
        if (
            confirmation.campaign_reference is not None
            and len(confirmation.campaign_reference.strip()) > _CAMPAIGN_REFERENCE_MAX_LENGTH
        ):
            return AntigravityPromoResult(outcome=AntigravityPromoOutcome.CONFIRMATION_REFUSED, changed=False)
        return None

    def _normalized_campaign_reference(self, confirmation: AntigravityPromoConfirmation) -> str | None:
        """The confirmation's campaign reference, blank-normalized, echo-only."""

        campaign_reference = confirmation.campaign_reference
        if campaign_reference is None:
            return None
        campaign_reference = campaign_reference.strip()
        return campaign_reference or None
