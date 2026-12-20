"""Antigravity account activation: a proof-gated, store-only first increment.

One narrow service turns upstream evidence about one stored Antigravity
account into at most one activation write -- and only for the separate
`ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION` program. The promo stays a
separate program that this module never touches, and the parent account's
lifecycle state, credentials and metadata are read-only here: nothing pauses,
bans, retires or re-imports an account as a side effect of activation.

The evidence chain is deliberately fail-closed:

1. the stored credentials are decrypted for immediate upstream use only;
2. the `loadCodeAssist` eligibility check must return
   `AntigravityEligibilityVerdict.CONFIRMED` -- explicit tier evidence plus a
   real quota project. The `free-tier` fallback is not eligibility proof, a
   missing project, an upstream rejection (including a
   `VALIDATION_REQUIRED` verification demand) and an incomplete response all
   refuse the activation before any write;
3. the `fetchAvailableModels` catalog probe must come back non-empty, so a
   dead or empty account never activates; the `retrieveUserQuotaSummary`
   probe runs only when the caller demands the stricter check
   (`require_quota_probe`);
4. only then does `ProviderActivationRepository.set_state` move
   `antigravity_account_activation` to `activated`, along the declared
   activation graph. An already-activated record is an idempotent fast path
   that skips the probes, and a record the graph refuses to move (a revoked
   one) is reported, not forced.

Every refusal and failure is a typed outcome value: no activation state
changes on the failure paths, no `failed` state is written on behalf of the
caller, and no outcome, error or repr carries credential material -- the
decrypted tokens exist only inside the probe call arguments.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum, unique
from typing import Final

from app.core.clients.antigravity import (
    AntigravityClientError,
    AntigravityEligibilityVerdict,
    fetch_available_models,
    fetch_quota_summary,
    load_code_assist,
)
from app.core.clients.codex import CodexClient
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.modules.account_providers.activations import ProviderActivationRepository
from app.modules.account_providers.descriptors import ActivationProgram, ProviderKey
from app.modules.account_providers.errors import ProviderStateTransitionError
from app.modules.account_providers.repository import (
    ProviderAccountCredentials,
    ProviderAccountRepository,
)
from app.modules.account_providers.states import ProviderActivationState

ACTIVATION_PROGRAM: Final[ActivationProgram] = ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION
ACTIVATION_PROVIDER: Final[ProviderKey] = ProviderKey.ANTIGRAVITY


@dataclass(frozen=True, slots=True)
class AntigravityActivationProbeOptions:
    """Egress and strictness options for one probe run.

    The probes reuse the shared client egress idioms: either a resolved
    upstream route or the explicit direct-egress opt-in, exactly like every
    other Antigravity client call.
    """

    route: ResolvedUpstreamRoute | None = None
    codex_client: CodexClient | None = None
    allow_direct_egress: bool = False
    require_quota_probe: bool = False


@dataclass(frozen=True, slots=True)
class AntigravityActivationEvidence:
    """What one probe run proved about one account, without credentials."""

    verdict: AntigravityEligibilityVerdict
    denial_reason: str | None
    project_id: str | None
    tier_id: str | None
    catalog_model_ids: tuple[str, ...]


AntigravityActivationProbe = Callable[
    [ProviderAccountCredentials, AntigravityActivationProbeOptions],
    Awaitable[AntigravityActivationEvidence],
]


async def probe_antigravity_account(
    credentials: ProviderAccountCredentials,
    options: AntigravityActivationProbeOptions,
) -> AntigravityActivationEvidence:
    """Run the upstream eligibility and catalog probes for one account.

    `loadCodeAssist` decides eligibility first; the catalog probe runs only on
    a confirmed verdict, because an unconfirmed account cannot activate
    regardless of what the catalog returns. The quota summary probe runs only
    when `options.require_quota_probe` demands it (it needs the discovered
    project). A probe failure raises `AntigravityClientError` to the caller --
    it never degrades into a weaker verdict.
    """

    load = await load_code_assist(
        credentials.access_token,
        route=options.route,
        codex_client=options.codex_client,
        allow_direct_egress=options.allow_direct_egress,
    )
    tier_id = load.paid_tier or load.current_tier
    if load.eligibility is not AntigravityEligibilityVerdict.CONFIRMED:
        return AntigravityActivationEvidence(
            verdict=load.eligibility,
            denial_reason=load.denial_reason,
            project_id=load.project_id,
            tier_id=tier_id,
            catalog_model_ids=(),
        )
    catalog = await fetch_available_models(
        credentials.access_token,
        project=load.project_id,
        route=options.route,
        codex_client=options.codex_client,
        allow_direct_egress=options.allow_direct_egress,
    )
    if options.require_quota_probe:
        # A confirmed verdict always carries a usable project, so the quota
        # probe's project requirement is satisfied here by construction.
        await fetch_quota_summary(
            credentials.access_token,
            project=load.project_id or "",
            route=options.route,
            codex_client=options.codex_client,
            allow_direct_egress=options.allow_direct_egress,
        )
    return AntigravityActivationEvidence(
        verdict=load.eligibility,
        denial_reason=load.denial_reason,
        project_id=load.project_id,
        tier_id=tier_id,
        catalog_model_ids=catalog.model_ids,
    )


@unique
class AntigravityActivationOutcome(str, Enum):
    """Typed result of one activation attempt; every non-activation is named."""

    ACTIVATED = "activated"
    ALREADY_ACTIVATED = "already_activated"
    ACCOUNT_MISSING = "account_missing"
    ELIGIBILITY_REFUSED = "eligibility_refused"
    CATALOG_REFUSED = "catalog_refused"
    PROBE_FAILED = "probe_failed"
    ACTIVATION_GRAPH_REFUSED = "activation_graph_refused"


@dataclass(frozen=True, slots=True)
class AntigravityActivationResult:
    """Outcome of one activation attempt, in domain terms.

    Carries the evidence facts the caller may render -- verdict, denial
    reason, project and tier ids, catalog size -- and never a credential
    value. `changed` is true only when the activation row moved.
    """

    outcome: AntigravityActivationOutcome
    changed: bool
    verdict: AntigravityEligibilityVerdict | None = None
    denial_reason: str | None = None
    project_id: str | None = None
    tier_id: str | None = None
    catalog_model_count: int = 0


class AntigravityAccountActivationService:
    """Activate `antigravity_account_activation` on one stored account, or refuse.

    The service reads exactly one stored Antigravity account, runs the probe
    seam, and writes through `ProviderActivationRepository` only. It declares
    no other program: the promo axis, the lifecycle axis and every other
    provider are untouched by construction, and a missing account or a
    refused move never produces a write.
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

    async def activate(
        self,
        account_key: str,
        *,
        options: AntigravityActivationProbeOptions | None = None,
    ) -> AntigravityActivationResult:
        """Attempt one proof-gated activation of `account_key`."""

        probe_options = options if options is not None else AntigravityActivationProbeOptions()

        current = await self._activations.get(ACTIVATION_PROVIDER, account_key, ACTIVATION_PROGRAM)
        if current is ProviderActivationState.ACTIVATED:
            return AntigravityActivationResult(
                outcome=AntigravityActivationOutcome.ALREADY_ACTIVATED,
                changed=False,
            )

        row = await self._accounts.get(ACTIVATION_PROVIDER, account_key)
        if row is None:
            return AntigravityActivationResult(
                outcome=AntigravityActivationOutcome.ACCOUNT_MISSING,
                changed=False,
            )
        credentials = self._accounts.decrypt_credentials(row)

        try:
            evidence = await self._probe(credentials, probe_options)
        except AntigravityClientError:
            # Client errors are credential-safe by contract; nothing here
            # adds context that could echo a token or upstream text.
            return AntigravityActivationResult(
                outcome=AntigravityActivationOutcome.PROBE_FAILED,
                changed=False,
            )

        if evidence.verdict is not AntigravityEligibilityVerdict.CONFIRMED:
            return AntigravityActivationResult(
                outcome=AntigravityActivationOutcome.ELIGIBILITY_REFUSED,
                changed=False,
                verdict=evidence.verdict,
                denial_reason=evidence.denial_reason,
                project_id=evidence.project_id,
                tier_id=evidence.tier_id,
                catalog_model_count=len(evidence.catalog_model_ids),
            )
        if not evidence.catalog_model_ids:
            return AntigravityActivationResult(
                outcome=AntigravityActivationOutcome.CATALOG_REFUSED,
                changed=False,
                verdict=evidence.verdict,
                denial_reason=evidence.denial_reason,
                project_id=evidence.project_id,
                tier_id=evidence.tier_id,
                catalog_model_count=0,
            )

        try:
            change = await self._activations.set_state(
                ACTIVATION_PROVIDER, account_key, ACTIVATION_PROGRAM, ProviderActivationState.ACTIVATED
            )
        except ProviderStateTransitionError:
            return AntigravityActivationResult(
                outcome=AntigravityActivationOutcome.ACTIVATION_GRAPH_REFUSED,
                changed=False,
                verdict=evidence.verdict,
                denial_reason=evidence.denial_reason,
                project_id=evidence.project_id,
                tier_id=evidence.tier_id,
                catalog_model_count=len(evidence.catalog_model_ids),
            )
        return AntigravityActivationResult(
            outcome=AntigravityActivationOutcome.ACTIVATED,
            changed=change.changed,
            verdict=evidence.verdict,
            denial_reason=evidence.denial_reason,
            project_id=evidence.project_id,
            tier_id=evidence.tier_id,
            catalog_model_count=len(evidence.catalog_model_ids),
        )
