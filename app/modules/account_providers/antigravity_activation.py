"""Antigravity account activation: proof-gated onboarding behind one durable pending.

One narrow service turns upstream evidence about one stored Antigravity
account into at most one activation write -- and only for the separate
`ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION` program. The promo stays a
separate program that this module never touches, and the parent account's
lifecycle state and credentials are read-only here: nothing pauses, bans,
retires or re-imports an account as a side effect of activation.

The evidence chain is deliberately fail-closed, and the upstream mutation is
deliberately single-shot:

1. the stored credentials are decrypted for immediate upstream use only;
2. the `loadCodeAssist` eligibility check must return
   `AntigravityEligibilityVerdict.CONFIRMED` (explicit tier evidence plus a
   real quota project) with a non-empty `fetchAvailableModels` catalog to
   activate an already-onboarded account. The `free-tier` fallback is not
   eligibility proof, an upstream rejection (including a
   `VALIDATION_REQUIRED` verification demand) and an incomplete response all
   refuse before any write;
3. a `missing_project` verdict -- explicit tier evidence, no quota project --
   is the only path that mutates upstream: the service first moves
   `antigravity_account_activation` durably to `pending`, then POSTs
   `onboardUser` exactly once per pending record. A record that is already
   `pending` or `failed` reconciles probe-first and never POSTs again, so a
   repeat or concurrent call can never fire a second onboarding;
4. the project the onboarding returned is not trusted on its own: the verify
   probe re-runs `loadCodeAssist` against that project and
   `fetchAvailableModels` and must re-prove project + eligibility + a
   non-empty catalog before the activation moves on;
5. the proven `provider_project_id` is stamped on the account row through the
   repository's conditional metadata write, guarded on the credential
   ciphertext the probes ran against. A fresher reimport therefore wins: the
   activation is reported `reimport_superseded`, the reimported metadata
   (including `access_expires_at`) stays untouched and nothing activates on
   stale evidence.

Outcome classification after the onboarding POST is typed and safe:

- a completed LRO without a project, an exhausted deadline, a transport
  failure and every other ambiguous upstream outcome leave the record
  `pending` (`pending` outcome) -- the next activation call reconciles with
  probes and still never re-POSTs;
- a definite upstream refusal (a rejected grant, a Terms-of-Service
  violation, a 4xx status or an equivalent Google RPC status) returns the
  typed `onboard_refused` failure and moves the record to `failed` along the
  declared graph; a record already `failed` stays `failed` without a POST.

All activation calls for one (account, program) are process-local
single-flight: concurrent callers wait on one lock and then observe the
settled durable state instead of racing the upstream mutation. Every refusal
and failure is a typed outcome value, no outcome, error or log line carries
credential material -- the decrypted tokens exist only inside the probe and
onboarding call arguments -- and the only metadata write is the guarded
project stamp above.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from enum import Enum, unique
from typing import Final

from app.core.clients.antigravity import (
    ANTIGRAVITY_ONBOARD_OPERATION_TIMEOUT_SECONDS,
    AntigravityClientError,
    AntigravityEligibilityVerdict,
    AntigravityInvalidGrantError,
    AntigravityTOSViolationError,
    fetch_available_models,
    fetch_quota_summary,
    load_code_assist,
    onboard_user,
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
from app.modules.account_providers.states import (
    ProviderActivationState,
    transition_activation_state,
)

logger = logging.getLogger(__name__)

ACTIVATION_PROGRAM: Final[ActivationProgram] = ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION
ACTIVATION_PROVIDER: Final[ProviderKey] = ProviderKey.ANTIGRAVITY

# Google RPC status identifiers that make an onboarding failure a definite
# upstream refusal rather than an ambiguous outcome. Everything else --
# transport errors, the exhausted onboarding deadline, malformed payloads and
# transient statuses such as `UNAVAILABLE` or `INTERNAL` -- leaves the durable
# record `pending`, because the POST may already be in flight upstream and a
# second POST could double-onboard the account.
_DEFINITE_ONBOARD_REFUSAL_RPC_CODES: Final[frozenset[str]] = frozenset(
    {"INVALID_ARGUMENT", "NOT_FOUND", "PERMISSION_DENIED", "FAILED_PRECONDITION", "UNAUTHENTICATED"}
)

# Process-local single-flight locks, one per (provider, account, program).
# asyncio locks bind to the running loop on first use, so a long-lived
# process keeps exactly one loop; the registry is filled without an await
# between the lookup and the insert, which makes it race-free under asyncio.
_SINGLE_FLIGHT_LOCKS: Final[dict[tuple[str, str, str], asyncio.Lock]] = {}


def _single_flight_lock(provider: str, account: str, program: str) -> asyncio.Lock:
    key = (provider, account, program)
    lock = _SINGLE_FLIGHT_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _SINGLE_FLIGHT_LOCKS[key] = lock
    return lock


def _is_definite_onboard_refusal(exc: AntigravityClientError) -> bool:
    """Classify one onboarding failure as a definite upstream refusal.

    Dedicated lifecycle errors (a rejected grant, a Terms-of-Service
    violation), an allowlisted Google RPC status and any HTTP 4xx answer are
    definite: upstream saw and refused this exact request. Everything else --
    transport failures, the exhausted deadline, malformed or truncated
    payloads and 5xx answers -- is an ambiguous outcome.
    """

    if isinstance(exc, (AntigravityInvalidGrantError, AntigravityTOSViolationError)):
        return True
    if exc.code in _DEFINITE_ONBOARD_REFUSAL_RPC_CODES:
        return True
    if exc.code.startswith("http_"):
        status = exc.code[len("http_") :]
        return status.isdigit() and 400 <= int(status) < 500
    return False


@dataclass(frozen=True, slots=True)
class AntigravityActivationProbeOptions:
    """Egress, strictness and onboarding options for one activation run.

    The probes and the onboarding reuse the shared client egress idioms:
    either a resolved upstream route or the explicit direct-egress opt-in,
    exactly like every other Antigravity client call. `project_hint` feeds the
    verify probe after an onboarding returned a project; the two onboarding
    timers bound the `onboardUser` LRO for callers that need a tighter
    deadline than the client defaults.
    """

    route: ResolvedUpstreamRoute | None = None
    codex_client: CodexClient | None = None
    allow_direct_egress: bool = False
    require_quota_probe: bool = False
    project_hint: str | None = None
    onboard_poll_interval_seconds: float | None = None
    onboard_operation_timeout_seconds: float = ANTIGRAVITY_ONBOARD_OPERATION_TIMEOUT_SECONDS


@dataclass(frozen=True, slots=True)
class AntigravityActivationEvidence:
    """What one probe run proved about one account, without credentials.

    `project_id` is the normalized quota project the response carried (the
    `project_hint` when upstream echoed it back), and `tier_id` is the
    explicitly named tier the verdict used -- the tier an onboarding may
    request, never the `free-tier` fallback.
    """

    verdict: AntigravityEligibilityVerdict
    denial_reason: str | None
    project_id: str | None
    tier_id: str | None
    catalog_model_ids: tuple[str, ...]


AntigravityActivationProbe = Callable[
    [ProviderAccountCredentials, AntigravityActivationProbeOptions],
    Awaitable[AntigravityActivationEvidence],
]

AntigravityOnboard = Callable[
    [ProviderAccountCredentials, str, AntigravityActivationProbeOptions],
    Awaitable[str],
]


async def probe_antigravity_account(
    credentials: ProviderAccountCredentials,
    options: AntigravityActivationProbeOptions,
) -> AntigravityActivationEvidence:
    """Run the upstream eligibility and catalog probes for one account.

    `loadCodeAssist` decides eligibility first -- with the `project_hint` from
    the verify step when one is set; the catalog probe runs only on a
    confirmed verdict, because an unconfirmed account cannot activate
    regardless of what the catalog returns. The quota summary probe runs only
    when `options.require_quota_probe` demands it (it needs the discovered
    project). A probe failure raises `AntigravityClientError` to the caller --
    it never degrades into a weaker verdict.
    """

    load = await load_code_assist(
        credentials.access_token,
        project=options.project_hint,
        route=options.route,
        codex_client=options.codex_client,
        allow_direct_egress=options.allow_direct_egress,
    )
    tier_id = load.eligibility_tier_id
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


async def onboard_antigravity_user(
    credentials: ProviderAccountCredentials,
    tier_id: str,
    options: AntigravityActivationProbeOptions,
) -> str:
    """Run the `onboardUser` LRO once and return the provisioned project ID.

    The client already fires exactly one POST per call and fails ambiguous
    outcomes as `deadline_exceeded` without a duplicate POST; the durable
    `pending` record around this call is what keeps retries from ever firing
    the second POST.
    """

    return await onboard_user(
        credentials.access_token,
        tier_id=tier_id,
        route=options.route,
        codex_client=options.codex_client,
        allow_direct_egress=options.allow_direct_egress,
        poll_interval_seconds=options.onboard_poll_interval_seconds,
        operation_timeout_seconds=options.onboard_operation_timeout_seconds,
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
    PENDING = "pending"
    ONBOARD_REFUSED = "onboard_refused"
    REIMPORT_SUPERSEDED = "reimport_superseded"
    ACTIVATION_GRAPH_REFUSED = "activation_graph_refused"


@dataclass(frozen=True, slots=True)
class AntigravityActivationResult:
    """Outcome of one activation attempt, in domain terms.

    Carries the evidence facts the caller may render -- verdict, denial
    reason, project and tier ids, catalog size -- and never a credential
    value. `changed` is true only when the activation row moved during this
    call: creating the durable `pending` record counts, a probe-only
    reconciliation that leaves the record untouched does not. `error_code` is
    the typed, credential-safe client error code (`deadline_exceeded`,
    `invalid_grant`, an allowlisted RPC status or `http_<status>`) when a
    client error produced the outcome.
    """

    outcome: AntigravityActivationOutcome
    changed: bool
    verdict: AntigravityEligibilityVerdict | None = None
    denial_reason: str | None = None
    project_id: str | None = None
    tier_id: str | None = None
    catalog_model_count: int = 0
    error_code: str | None = None


class AntigravityAccountActivationService:
    """Activate `antigravity_account_activation` on one stored account, or refuse.

    The service reads exactly one stored Antigravity account, runs the probe
    and onboarding seams, and writes through the account and activation
    repositories only. It declares no other program: the promo axis, the
    lifecycle axis and every other provider are untouched by construction,
    and a missing account or a refused move never produces an activation
    write. All calls for one (account, program) are single-flight within the
    process, so a repeat or concurrent caller observes the settled durable
    state instead of racing the onboarding POST.
    """

    __slots__ = ("_accounts", "_activations", "_onboard", "_probe")

    def __init__(
        self,
        accounts: ProviderAccountRepository,
        activations: ProviderActivationRepository,
        *,
        probe: AntigravityActivationProbe = probe_antigravity_account,
        onboard: AntigravityOnboard = onboard_antigravity_user,
    ) -> None:
        self._accounts = accounts
        self._activations = activations
        self._probe = probe
        self._onboard = onboard

    async def activate(
        self,
        account_key: str,
        *,
        options: AntigravityActivationProbeOptions | None = None,
    ) -> AntigravityActivationResult:
        """Attempt one proof-gated activation of `account_key`.

        Single-flight per (provider, account, program): concurrent callers
        wait here, then read the settled activation state -- at most one of
        them can ever reach the onboarding POST.
        """

        probe_options = options if options is not None else AntigravityActivationProbeOptions()
        lock = _single_flight_lock(ACTIVATION_PROVIDER.value, account_key, ACTIVATION_PROGRAM.value)
        async with lock:
            result = await self._activate_locked(account_key, probe_options)
        logger.info(
            "Antigravity account activation account=%s outcome=%s changed=%s error_code=%s",
            account_key,
            result.outcome.value,
            result.changed,
            result.error_code,
        )
        return result

    async def _activate_locked(
        self,
        account_key: str,
        probe_options: AntigravityActivationProbeOptions,
    ) -> AntigravityActivationResult:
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
        # The credential generation the probes run against. The metadata stamp
        # is guarded on these bytes, so a reimport that lands while the probes
        # run supersedes this attempt instead of inheriting its evidence.
        expected_access_token_encrypted = row.access_token_encrypted

        try:
            evidence = await self._probe(credentials, probe_options)
        except AntigravityClientError as exc:
            # Client errors are credential-safe by contract; nothing here
            # adds context that could echo a token or upstream text.
            return AntigravityActivationResult(
                outcome=AntigravityActivationOutcome.PROBE_FAILED,
                changed=False,
                error_code=exc.code,
            )

        if evidence.verdict is AntigravityEligibilityVerdict.CONFIRMED:
            if not evidence.project_id or not evidence.catalog_model_ids:
                # A confirmed verdict carries a project by contract; an
                # injectable probe violating that, or an empty catalog, is
                # unproven evidence and never activates.
                return AntigravityActivationResult(
                    outcome=AntigravityActivationOutcome.CATALOG_REFUSED,
                    changed=False,
                    verdict=evidence.verdict,
                    denial_reason=evidence.denial_reason,
                    project_id=evidence.project_id,
                    tier_id=evidence.tier_id,
                    catalog_model_count=len(evidence.catalog_model_ids),
                )
            return await self._finish_activation(
                account_key,
                evidence,
                expected_access_token_encrypted,
                current_state=current,
            )
        if evidence.verdict is AntigravityEligibilityVerdict.MISSING_PROJECT:
            # Eligible but not onboarded. An already-pending record reconciles
            # probe-first and never re-POSTs; a failed record stays failed
            # (its refusal was definite); only a fresh record starts the
            # single-shot onboarding.
            if current is ProviderActivationState.PENDING:
                return AntigravityActivationResult(
                    outcome=AntigravityActivationOutcome.PENDING,
                    changed=False,
                    verdict=evidence.verdict,
                    denial_reason=evidence.denial_reason,
                    project_id=evidence.project_id,
                    tier_id=evidence.tier_id,
                    catalog_model_count=len(evidence.catalog_model_ids),
                )
            if current is ProviderActivationState.FAILED or not evidence.tier_id:
                return AntigravityActivationResult(
                    outcome=AntigravityActivationOutcome.ONBOARD_REFUSED,
                    changed=False,
                    verdict=evidence.verdict,
                    denial_reason=evidence.denial_reason,
                    project_id=evidence.project_id,
                    tier_id=evidence.tier_id,
                    catalog_model_count=len(evidence.catalog_model_ids),
                )
            return await self._onboard_and_verify(
                account_key,
                credentials,
                evidence,
                expected_access_token_encrypted,
                probe_options,
            )
        return AntigravityActivationResult(
            outcome=AntigravityActivationOutcome.ELIGIBILITY_REFUSED,
            changed=False,
            verdict=evidence.verdict,
            denial_reason=evidence.denial_reason,
            project_id=evidence.project_id,
            tier_id=evidence.tier_id,
            catalog_model_count=len(evidence.catalog_model_ids),
        )

    async def _onboard_and_verify(
        self,
        account_key: str,
        credentials: ProviderAccountCredentials,
        evidence: AntigravityActivationEvidence,
        expected_access_token_encrypted: bytes,
        probe_options: AntigravityActivationProbeOptions,
    ) -> AntigravityActivationResult:
        """Run the single-shot onboarding behind a durable `pending` record.

        The record moves to `pending` before the POST, so any crash, timeout
        or ambiguous outcome after it leaves a durable marker that makes every
        later call reconcile with probes instead of re-POSTing. A definite
        upstream refusal moves the record to `failed` along the declared
        graph and returns the typed failure.
        """

        pending_result = AntigravityActivationResult(
            outcome=AntigravityActivationOutcome.PENDING,
            changed=True,
            verdict=evidence.verdict,
            denial_reason=evidence.denial_reason,
            project_id=evidence.project_id,
            tier_id=evidence.tier_id,
            catalog_model_count=len(evidence.catalog_model_ids),
        )
        try:
            await self._activations.set_state(
                ACTIVATION_PROVIDER, account_key, ACTIVATION_PROGRAM, ProviderActivationState.PENDING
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
        try:
            project = await self._onboard(credentials, evidence.tier_id or "", probe_options)
        except AntigravityClientError as exc:
            if not _is_definite_onboard_refusal(exc):
                # Ambiguous outcome: the POST may be in flight upstream. The
                # record stays pending and the next call reconciles.
                return replace(pending_result, error_code=exc.code)
            try:
                await self._activations.set_state(
                    ACTIVATION_PROVIDER, account_key, ACTIVATION_PROGRAM, ProviderActivationState.FAILED
                )
            except ProviderStateTransitionError:
                return replace(
                    pending_result,
                    outcome=AntigravityActivationOutcome.ONBOARD_REFUSED,
                    changed=False,
                    error_code=exc.code,
                )
            return AntigravityActivationResult(
                outcome=AntigravityActivationOutcome.ONBOARD_REFUSED,
                changed=True,
                verdict=evidence.verdict,
                denial_reason=evidence.denial_reason,
                project_id=evidence.project_id,
                tier_id=evidence.tier_id,
                catalog_model_count=len(evidence.catalog_model_ids),
                error_code=exc.code,
            )
        # The provisioned project is not trusted on its own: re-prove
        # project + eligibility + catalog against it before activating.
        verify_options = replace(probe_options, project_hint=project)
        try:
            verified = await self._probe(credentials, verify_options)
        except AntigravityClientError as exc:
            return replace(pending_result, error_code=exc.code)
        if (
            verified.verdict is AntigravityEligibilityVerdict.CONFIRMED
            and verified.project_id == project
            and verified.catalog_model_ids
        ):
            return await self._finish_activation(
                account_key,
                verified,
                expected_access_token_encrypted,
                current_state=ProviderActivationState.PENDING,
            )
        return replace(
            pending_result,
            verdict=verified.verdict,
            denial_reason=verified.denial_reason,
            project_id=verified.project_id,
            tier_id=verified.tier_id,
            catalog_model_count=len(verified.catalog_model_ids),
        )

    async def _finish_activation(
        self,
        account_key: str,
        evidence: AntigravityActivationEvidence,
        expected_access_token_encrypted: bytes,
        *,
        current_state: ProviderActivationState,
    ) -> AntigravityActivationResult:
        refused = AntigravityActivationResult(
            outcome=AntigravityActivationOutcome.ACTIVATION_GRAPH_REFUSED,
            changed=False,
            verdict=evidence.verdict,
            denial_reason=evidence.denial_reason,
            project_id=evidence.project_id,
            tier_id=evidence.tier_id,
            catalog_model_count=len(evidence.catalog_model_ids),
        )
        try:
            transition_activation_state(current_state, ProviderActivationState.ACTIVATED)
        except ProviderStateTransitionError:
            return refused
        stamped = await self._accounts.set_provider_project_id_if_unchanged(
            ACTIVATION_PROVIDER,
            account_key,
            expected_access_token_encrypted=expected_access_token_encrypted,
            provider_project_id=evidence.project_id or "",
        )
        if not stamped:
            # A fresher reimport replaced the credentials while the probes
            # ran: its row metadata (project, access expiry) stays exactly as
            # reimported and this attempt activates nothing.
            return AntigravityActivationResult(
                outcome=AntigravityActivationOutcome.REIMPORT_SUPERSEDED,
                changed=False,
                verdict=evidence.verdict,
                denial_reason=evidence.denial_reason,
                project_id=evidence.project_id,
                tier_id=evidence.tier_id,
                catalog_model_count=len(evidence.catalog_model_ids),
            )
        try:
            change = await self._activations.set_state(
                ACTIVATION_PROVIDER, account_key, ACTIVATION_PROGRAM, ProviderActivationState.ACTIVATED
            )
        except ProviderStateTransitionError:
            # The record moved between the graph pre-check and the write (a
            # cross-process actor); the proven project stays stamped but the
            # activation move is reported, not forced.
            return refused
        return AntigravityActivationResult(
            outcome=AntigravityActivationOutcome.ACTIVATED,
            changed=change.changed,
            verdict=evidence.verdict,
            denial_reason=evidence.denial_reason,
            project_id=evidence.project_id,
            tier_id=evidence.tier_id,
            catalog_model_count=len(evidence.catalog_model_ids),
        )
