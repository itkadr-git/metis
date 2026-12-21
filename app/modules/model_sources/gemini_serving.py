"""Serving-side opener for Gemini-owned model sources (subscription slice).

The bridge between a selected ``gemini_subscription`` model source and the
account machinery: this module acquires one ACTIVE Gemini provider account
through :class:`~app.modules.account_providers.serving.ProviderServingPool`,
resolves the request's egress route, resolves the account's Cloud Code project
(official ``loadCodeAssist`` / ``onboardUser`` setup), opens one adapted stream
(or a native non-streaming completion) through
:mod:`app.modules.model_sources.gemini`, and settles the lease's serving
health exactly once at the end of the stream -- reusing the Grok source's
settlement machinery verbatim (one pool abstraction, one settler, one latch)
with this kind's own error-to-health table.

Egress follows the repository-wide serving policy: the resolved service egress
route (``scope="service"``) when upstream proxy routing is enabled, and direct
native egress only when the resolver returns ``None`` -- the same
``allow_direct_egress=route is None`` degradation every account-serving path
uses. Routing-enabled-but-broken configurations raise before any account is
used. Plaintext credentials exist only inside the acquired lease; nothing here
logs, stores or echoes a token, and every client-facing failure carries a
fixed, credential-safe message.

Project setup is discovery, never invention: a persisted ``provider_project_id``
is reused without another setup exchange; otherwise the official ``loadCodeAssist``
metadata probe decides. A current tier with a returned Cloud Code project is
persisted compare-and-set (the repository's conditional project write, guarded
by the credential generation captured at acquire time) and used. Without a
current tier the default ``allowedTiers`` entry (or the official LEGACY
fallback) drives ``onboardUser``: the free tier onboards without a project --
supplying one is a precondition failure upstream -- while every other tier
onboards only with a really available project. A long-running onboarding
operation is polled within the transport's fixed bound, and only the project
the operation returned is persisted. Nothing is ever borrowed from the
Antigravity provider or inferred from the Google identity alone, and an
account whose project cannot be verified answers the fixed
``gemini_project_required`` verdict instead of dispatching an invented one.

Credential refresh is one bounded exchange, not a retry loop: when the stored
access token is rejected upstream (the mapped credential rejections) and the
lease carries the durable Google refresh token, the module refreshes exactly
once through :func:`~app.core.clients.google_oauth.refresh_google_tokens` and
retries the whole operation (project setup plus open) once with the minted
token. When the grant returns an ``expires_at`` fact it is persisted through
the pool's compare-and-set rotation -- a lost race (another replica or an
operator reimport rotated first) answers the fixed credential error and
settles release; without an expiry fact nothing is fabricated or persisted and
the minted token stays in memory for this request only. An exchange failure or
a second credential rejection settles ``REAUTH_REQUIRED``. A client departure
mid-stream is release-equivalent and never triggers a refresh.

Health settlement is keyed on the upstream outcome and nothing else: a success
terminal credits the account, credential rejections move it to
``REAUTH_REQUIRED`` through the pool's conditional transition, upstream rate
limits and quota exhaustion cool it down with the pool's own bounded backoff,
request-shape refusals and the missing-project verdict are application verdicts
and settle as plain releases, and transport, deadline, truncation and protocol
failures cool it as transient. A client departure -- during the setup, during
the open, before the body started, or mid-stream -- is release-equivalent and
never demotes an otherwise healthy account. A mapped error from the setup or
the adapter settles through the same table, so a rejected open both answers
the client and updates the pool honestly.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from typing import Final

from app.core.clients.gemini_code_assist import (
    GeminiCodeAssistError,
    await_code_assist_operation,
    load_code_assist,
    onboard_user,
)
from app.core.clients.google_oauth import refresh_google_tokens
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.crypto import TokenEncryptor
from app.core.types import JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute, resolve_upstream_route
from app.core.utils.json_guards import is_json_list, is_json_mapping
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import GEMINI_PROVIDER
from app.modules.account_providers.errors import AccountProviderError
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ProviderServingPool, ServingFailureKind, ServingLease
from app.modules.model_sources.forwarding import (
    ModelSourceForwardingError,
    SourceResponsesCompletion,
    SourceResponsesStream,
    SourceUsageHolder,
    source_stream_idle_seconds,
)
from app.modules.model_sources.gemini import (
    GeminiStreamOutcome,
    complete_gemini_response,
    gemini_transport_rejection_error,
    open_gemini_responses_stream,
)
from app.modules.model_sources.gemini_responses import gemini_source_payload_refusal
from app.modules.model_sources.grok_serving import (
    _HEALTH_AUTH_REJECTED,
    _HEALTH_RELEASE,
    _HEALTH_SUCCESS,
    _error_code,
    _forwarding_error,
    _HealthSettlingTransport,
    _LeaseHealthSettler,
)

logger = logging.getLogger(__name__)

# Request-log attribution for a Gemini-owned dispatch; the request-log row is
# owned by ``SourceDispatch``, which reads this through the route.
GEMINI_SOURCE_UPSTREAM_TRANSPORT: Final[str] = "gemini_code_assist_http"
# Resolver operation tag (diagnostics only; the resolver ignores its value).
GEMINI_SOURCE_ROUTE_OPERATION: Final[str] = "gemini_code_assist_source"

# Fixed client-facing verdict for a pool that cannot serve right now.
GEMINI_NO_ACTIVE_ACCOUNT_CODE: Final[str] = "gemini_no_active_account"
GEMINI_NO_ACTIVE_ACCOUNT_MESSAGE: Final[str] = (
    "No active Gemini provider account is available to serve this request; add or reauthorize a Gemini account"
)
# Fixed client-facing verdicts for egress, credential and setup problems.
# Bodies and resolver reasons are never echoed: both can embed proxy
# credentials or token material.
GEMINI_EGRESS_UNRESOLVED_CODE: Final[str] = "model_source_unreachable"
GEMINI_EGRESS_UNRESOLVED_MESSAGE: Final[str] = (
    "The Gemini subscription source has no usable upstream egress route; check the upstream proxy settings"
)
GEMINI_CREDENTIALS_UNUSABLE_CODE: Final[str] = "model_source_credentials_error"
GEMINI_CREDENTIALS_UNUSABLE_MESSAGE: Final[str] = "The Gemini subscription credentials cannot be used for serving"
GEMINI_PROJECT_REQUIRED_CODE: Final[str] = "gemini_project_required"
GEMINI_PROJECT_REQUIRED_MESSAGE: Final[str] = (
    "The Gemini account has no verified Cloud Code project; onboard the account in Gemini CLI or reimport it "
    "with a project before serving"
)
GEMINI_MAPPING_LOST_MESSAGE: Final[str] = (
    "The Gemini subscription source lost its upstream model mapping; set upstream_model on the source model"
)
_GEMINI_SETUP_INVALID_MESSAGE: Final[str] = (
    "Gemini Code Assist onboarding returned an operation this source cannot poll"
)

# Official client metadata (gemini-cli ``setup.ts`` ``coreClientMetadata``):
# the plugin identity the Cloud Code API expects for Gemini CLI subscription
# accounts. Antigravity's plugin identity is never used here.
_CODE_ASSIST_METADATA: Final[dict[str, str]] = {
    "ideType": "IDE_UNSPECIFIED",
    "platform": "PLATFORM_UNSPECIFIED",
    "pluginType": "GEMINI",
}
# Tier ids (gemini-cli ``UserTierId``). The free tier onboards without a
# project; the LEGACY fallback tier (setup.ts ``getOnboardTier``) needs one.
_GEMINI_FREE_TIER_ID: Final[str] = "free-tier"
_GEMINI_LEGACY_TIER_ID: Final[str] = "legacy-tier"

# Health verdicts. ``ServingFailureKind`` members double as verdicts for the
# failure classes the pool itself defines, so a verdict is ``str |
# ServingFailureKind`` throughout. Mapped adapter error codes -> lease health:
# credential rejections go through the pool's conditional ACTIVE ->
# REAUTH_REQUIRED transition; the rate-limit and quota classes cool the
# account down; the request-shape refusals and the missing-project verdict are
# application verdicts (release); every other upstream-side mapped failure
# (transport loss, deadline, truncation, protocol, oversize) is transient.
_GEMINI_HEALTH_ERROR_VERDICTS: Final[Mapping[str, str | ServingFailureKind]] = {
    "model_source_credentials_error": _HEALTH_AUTH_REJECTED,
    "gemini_rate_limited": ServingFailureKind.RATE_LIMITED,
    "gemini_quota_exhausted": ServingFailureKind.QUOTA_EXHAUSTED,
    "gemini_project_required": _HEALTH_RELEASE,
    "model_source_history_unsupported": _HEALTH_RELEASE,
    "model_source_tools_unsupported": _HEALTH_RELEASE,
    "model_source_continuity_unsupported": _HEALTH_RELEASE,
    "model_source_invalid_request": _HEALTH_RELEASE,
}
_GEMINI_HEALTH_DEFAULT_ERROR_VERDICT: Final[ServingFailureKind] = ServingFailureKind.TRANSIENT

# Replica-local serving pool for the Gemini provider. Rotation and cooldown
# tables are this object's memory, so one process shares one pool; tests
# substitute the attribute directly (``gemini_serving._pool``) or pass a pool.
_pool: ProviderServingPool | None = None


def _gemini_serving_pool() -> ProviderServingPool:
    global _pool
    if _pool is None:
        _pool = ProviderServingPool(SessionLocal, TokenEncryptor())
    return _pool


def _verdict_from_error_code(code: str | None) -> str | ServingFailureKind:
    if code is None:
        return _GEMINI_HEALTH_DEFAULT_ERROR_VERDICT
    return _GEMINI_HEALTH_ERROR_VERDICTS.get(code, _GEMINI_HEALTH_DEFAULT_ERROR_VERDICT)


def _is_credentials_rejection(exc: ModelSourceForwardingError) -> bool:
    return _error_code(exc.payload) == GEMINI_CREDENTIALS_UNUSABLE_CODE


# Holder terminal kinds that count as served successes. ``incomplete`` is a
# success unless the outcome decoded a content filter: a max-output-tokens cap
# is a generation the upstream served; a safety refusal is an application
# verdict with no serving-health signal.
_SUCCESS_TERMINAL_KINDS: Final[frozenset[str]] = frozenset({"completed", "incomplete"})


def _verdict_from_stream_outcome(
    outcome: GeminiStreamOutcome | None, holder_terminal_kind: str | None
) -> str | ServingFailureKind:
    """The lease health of one adapted stream's normal end."""
    if outcome is not None and outcome.terminal == "content_filter":
        return _HEALTH_RELEASE
    if holder_terminal_kind in _SUCCESS_TERMINAL_KINDS:
        return _HEALTH_SUCCESS
    if holder_terminal_kind is None:
        # The stream ended without a terminal: the upstream broke off
        # mid-answer (the adapter ends the body cleanly on truncation).
        return ServingFailureKind.TRANSIENT
    # A failure terminal the upstream itself sent: no serving-health signal.
    return _HEALTH_RELEASE


def _verdict_from_completion(payload: Mapping[str, JsonValue]) -> str | ServingFailureKind:
    """The lease health of one projected non-streaming completion."""
    status = payload.get("status")
    if status == "incomplete":
        details = payload.get("incomplete_details")
        reason = details.get("reason") if is_json_mapping(details) else None
        return _HEALTH_RELEASE if reason == "content_filter" else _HEALTH_SUCCESS
    if status == "completed":
        return _HEALTH_SUCCESS
    return _HEALTH_RELEASE


async def _gemini_health_body(
    inner: AsyncIterator[bytes],
    holder: SourceUsageHolder,
    outcome: GeminiStreamOutcome | None,
    settler: _LeaseHealthSettler,
    state: dict[str, bool],
    *,
    scheduler: Scheduler,
) -> AsyncIterator[bytes]:
    """Relay the adapted stream's frames, settling the lease exactly once.

    The verdict is fixed before any ``finally`` runs: a normal end reads the
    stream outcome and the parser's terminal kind, a mapped adapter error reads
    the error code, and a client departure (cancellation or the
    ``GeneratorExit`` an early ``aclose()`` delivers) is release-equivalent.
    Settlement happens in ``finally`` so it cannot be skipped by any teardown
    order above this layer.
    """
    verdict: str | ServingFailureKind = _HEALTH_RELEASE
    try:
        state["started"] = True
        async for chunk in inner:
            yield chunk
        verdict = _verdict_from_stream_outcome(outcome, holder.terminal_kind)
    except ModelSourceForwardingError as exc:
        verdict = _verdict_from_error_code(_error_code(exc.payload))
        raise
    except (asyncio.CancelledError, GeneratorExit):
        verdict = _HEALTH_RELEASE
        raise
    finally:
        await settler.settle(verdict, scheduler=scheduler)


def _with_gemini_health_settlement(
    stream: SourceResponsesStream,
    settler: _LeaseHealthSettler,
    outcome: GeminiStreamOutcome | None,
    *,
    scheduler: Scheduler,
) -> SourceResponsesStream:
    """Rebuild the adapted stream with the lease settlement attached.

    The body iterator settles from the stream's own outcome (terminal state,
    mapped error, client departure); the transport latch covers the body that
    never started. The result is a plain ``SourceResponsesStream``, so the
    dispatch owner consumes it exactly like an OpenAI-compatible stream.
    """
    state: dict[str, bool] = {"started": False}
    return SourceResponsesStream(
        body=_gemini_health_body(
            stream.body,
            stream.usage_holder,
            outcome,
            settler,
            state,
            scheduler=scheduler,
        ),
        usage_holder=stream.usage_holder,
        upstream_status_code=stream.upstream_status_code,
        transport=_HealthSettlingTransport(stream.transport, settler, state, scheduler=scheduler)
        if stream.transport is not None
        else None,
    )


async def _persist_provider_project(lease: ServingLease, project_id: str) -> bool:
    """Conditionally stamp one verified Cloud Code project on the account row.

    The write is the repository's conditional project update: it applies only
    while the row still holds the credential generation this lease was acquired
    against, so a fresher reimport wins and nothing is overwritten. ``False``
    is a lost race, not an error; the verified project stays usable in-request.
    """
    async with SessionLocal() as session:
        repo = ProviderAccountRepository(session, TokenEncryptor())
        return await repo.set_provider_project_id_if_unchanged(
            lease.provider_key,
            lease.account_key,
            expected_access_token_encrypted=lease.expected_access_token_encrypted,
            provider_project_id=project_id,
        )


def _project_id_from(value: JsonValue | None) -> str | None:
    """The Cloud Code project id of a ``cloudaicompanionProject`` value.

    ``loadCodeAssist`` returns the id as a string; the onboarding LRO returns
    ``{"id": ...}``. Both spellings are read; anything else (and anything
    empty) yields ``None`` -- a project is never invented from surrounding
    fields.
    """
    if isinstance(value, str):
        return value.strip() or None
    if is_json_mapping(value):
        inner = value.get("id")
        if isinstance(inner, str) and inner.strip():
            return inner
    return None


def _tier_id(tier: JsonValue | None) -> str | None:
    if isinstance(tier, str):
        return tier.strip() or None
    if is_json_mapping(tier):
        value = tier.get("id")
        return value if isinstance(value, str) and value.strip() else None
    return None


def _default_onboard_tier(response: Mapping[str, JsonValue]) -> str:
    """The tier id the no-current-tier onboarding uses (setup.ts ``getOnboardTier``).

    The first ``allowedTiers`` entry flagged ``isDefault``; without one, the
    official LEGACY fallback (which requires a user-defined project). The tier
    is used only to shape the ``onboardUser`` request -- never persisted and
    never reported.
    """
    allowed = response.get("allowedTiers")
    if is_json_list(allowed):
        for tier in allowed:
            if is_json_mapping(tier) and tier.get("isDefault") is True:
                tier_id = _tier_id(tier)
                if tier_id is not None:
                    return tier_id
    return _GEMINI_LEGACY_TIER_ID


async def _persist_verified_project(lease: ServingLease, project_id: str) -> tuple[str, ServingLease]:
    """Persist one verified project best-effort; the in-memory lease carries it either way.

    Stamping the returned lease (same credential guards, project filled) lets a
    later refresh in the same request carry the discovered project into the
    retried attempt instead of re-discovering it.
    """
    stamped = replace(lease, provider_project_id=project_id)
    try:
        await _persist_provider_project(stamped, project_id)
    except Exception as exc:
        logger.warning(
            "gemini_serving_project_persist_failed account_key=%s exception_type=%s",
            lease.account_key,
            type(exc).__name__,
        )
    return project_id, stamped


async def _resolve_cloud_code_project(
    *,
    lease: ServingLease,
    access_token: str,
    route: ResolvedUpstreamRoute | None,
    scheduler: Scheduler,
    clock: Clock,
) -> tuple[str | None, ServingLease]:
    """The account's Cloud Code project, discovered through the official setup flow.

    A persisted ``provider_project_id`` is reused without another exchange.
    Otherwise ``loadCodeAssist`` decides: a current tier with a returned
    project is persisted compare-and-set and used; without a current tier the
    default allowed tier drives ``onboardUser`` (free tier without a project,
    every other tier only with a really available project) and only the
    project the bounded operation returned is persisted. A setup exchange that
    cannot produce a verified project answers the fixed
    ``gemini_project_required`` verdict.
    """
    stored = lease.provider_project_id
    if isinstance(stored, str) and stored.strip():
        return stored, lease
    try:
        response = await load_code_assist(
            {"metadata": dict(_CODE_ASSIST_METADATA)},
            access_token=access_token,
            route=route,
            allow_direct_egress=route is None,
        )
    except GeminiCodeAssistError as exc:
        raise gemini_transport_rejection_error(exc) from None
    load_project = _project_id_from(response.get("cloudaicompanionProject"))
    if response.get("currentTier") is not None:
        if load_project is None:
            raise _forwarding_error(502, GEMINI_PROJECT_REQUIRED_CODE, GEMINI_PROJECT_REQUIRED_MESSAGE)
        return await _persist_verified_project(lease, load_project)
    tier_id = _default_onboard_tier(response)
    onboard_project = load_project
    if onboard_project is None and tier_id != _GEMINI_FREE_TIER_ID:
        raise _forwarding_error(502, GEMINI_PROJECT_REQUIRED_CODE, GEMINI_PROJECT_REQUIRED_MESSAGE)
    metadata = dict(_CODE_ASSIST_METADATA)
    onboard_payload: dict[str, JsonValue] = {"tierId": tier_id, "metadata": metadata}
    if onboard_project is not None:
        onboard_payload["cloudaicompanionProject"] = onboard_project
        metadata["duetProject"] = onboard_project
    try:
        operation = await onboard_user(
            onboard_payload,
            access_token=access_token,
            route=route,
            allow_direct_egress=route is None,
        )
    except GeminiCodeAssistError as exc:
        raise gemini_transport_rejection_error(exc) from None
    if not operation.done:
        if not operation.name:
            raise _forwarding_error(502, "invalid_upstream_response", _GEMINI_SETUP_INVALID_MESSAGE)
        try:
            operation = await await_code_assist_operation(
                operation.name,
                access_token=access_token,
                route=route,
                allow_direct_egress=route is None,
                scheduler=scheduler,
                clock=clock,
            )
        except GeminiCodeAssistError as exc:
            raise gemini_transport_rejection_error(exc) from None
    lro_project = _project_id_from(operation.response.get("cloudaicompanionProject")) if operation.response else None
    project = lro_project if lro_project is not None else onboard_project
    if project is None:
        raise _forwarding_error(502, GEMINI_PROJECT_REQUIRED_CODE, GEMINI_PROJECT_REQUIRED_MESSAGE)
    return await _persist_verified_project(lease, project)


async def _refresh_google_credentials(
    pool: ProviderServingPool,
    lease: ServingLease,
    route: ResolvedUpstreamRoute | None,
    settler: _LeaseHealthSettler,
    *,
    scheduler: Scheduler,
) -> tuple[ServingLease, str]:
    """One bounded Google grant refresh; its outcome settles the lease exactly once.

    The durable refresh token travels only as the exchange's in-flight
    argument; a rejected exchange (any failure class) demotes the account
    through the pool's conditional transition and surfaces the fixed
    credential-safe error. An upstream ``expires_at`` fact is persisted through
    the pool's compare-and-set rotation; a lost race settles release, and
    without the fact nothing is fabricated or persisted -- the minted token
    stays in memory for this request only. Exception text is never echoed:
    only its type is logged.
    """
    try:
        tokens = await refresh_google_tokens(
            refresh_token=lease.credentials.refresh_token or "",
            route=route,
            allow_direct_egress=route is None,
        )
    except Exception as exc:
        logger.warning(
            "gemini_serving_google_refresh_failed account_key=%s exception_type=%s",
            lease.account_key,
            type(exc).__name__,
        )
        await settler.settle(_HEALTH_AUTH_REJECTED, scheduler=scheduler)
        raise _forwarding_error(502, GEMINI_CREDENTIALS_UNUSABLE_CODE, GEMINI_CREDENTIALS_UNUSABLE_MESSAGE) from None
    access_token = tokens.access_token
    refreshed_lease = lease
    if tokens.expires_at is not None:
        persisted = await pool.persist_rotation(
            lease,
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            access_expires_at=tokens.expires_at,
        )
        if persisted is None:
            # The stored credential generation moved under this lease (a
            # concurrent rotation or an operator reimport): nothing of ours is
            # written, the winner owns the row, and the account needs no
            # demotion -- release-equivalent.
            await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
            raise _forwarding_error(
                502, GEMINI_CREDENTIALS_UNUSABLE_CODE, GEMINI_CREDENTIALS_UNUSABLE_MESSAGE
            ) from None
        refreshed_lease = persisted
        access_token = persisted.credentials.access_token
    return refreshed_lease, access_token


async def _open_with_project(
    payload: Mapping[str, JsonValue],
    *,
    access_token: str,
    project: str | None,
    route: ResolvedUpstreamRoute | None,
    upstream_model: str,
    public_model: str,
    base_url: str | None,
    streaming: bool,
    scheduler: Scheduler,
    clock: Clock,
    outcome: GeminiStreamOutcome | None = None,
) -> SourceResponsesStream | SourceResponsesCompletion:
    """Open one adapted stream (or run the native completion) with a resolved project."""
    if streaming:
        return await open_gemini_responses_stream(
            payload,
            access_token=access_token,
            model=upstream_model,
            public_model=public_model,
            project=project,
            route=route,
            allow_direct_egress=route is None,
            base_url=base_url,
            idle_timeout_seconds=source_stream_idle_seconds(),
            scheduler=scheduler,
            clock=clock,
            outcome=outcome,
        )
    return await complete_gemini_response(
        payload,
        access_token=access_token,
        model=upstream_model,
        public_model=public_model,
        project=project,
        route=route,
        allow_direct_egress=route is None,
        base_url=base_url,
    )


async def _open_gemini_source(
    payload: Mapping[str, JsonValue],
    *,
    pool: ProviderServingPool | None,
    scheduler: Scheduler,
    clock: Clock,
    streaming: bool,
) -> SourceResponsesStream | SourceResponsesCompletion:
    """The shared pipeline: refusal, account, egress, setup, refresh, open, health."""
    # The capability refusal answers before any account is acquired: no lease
    # is spent on a payload the adapter cannot translate.
    refusal = gemini_source_payload_refusal(payload)
    if refusal is not None:
        raise refusal
    serving_pool = pool if pool is not None else _gemini_serving_pool()
    try:
        lease = await serving_pool.acquire(GEMINI_PROVIDER)
    except AccountProviderError:
        # Undecryptable stored credentials: the account cannot serve, and the
        # error text names identities only.
        raise _forwarding_error(502, GEMINI_CREDENTIALS_UNUSABLE_CODE, GEMINI_CREDENTIALS_UNUSABLE_MESSAGE) from None
    if lease is None:
        raise _forwarding_error(503, GEMINI_NO_ACTIVE_ACCOUNT_CODE, GEMINI_NO_ACTIVE_ACCOUNT_MESSAGE)
    settler = _LeaseHealthSettler(serving_pool, lease)
    try:
        async with SessionLocal() as session:
            route = await resolve_upstream_route(
                session,
                account_id=None,
                operation=GEMINI_SOURCE_ROUTE_OPERATION,
                scope="service",
            )
    except Exception:
        # Routing enabled but the pool unusable, or the settings store
        # unreadable: no account was contacted. Release-equivalent settlement.
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        raise _forwarding_error(502, GEMINI_EGRESS_UNRESOLVED_CODE, GEMINI_EGRESS_UNRESOLVED_MESSAGE) from None
    upstream_model = payload.get("model")
    public_model = payload.get("public_model")
    if (
        not isinstance(upstream_model, str)
        or not upstream_model.strip()
        or not isinstance(public_model, str)
        or not public_model.strip()
    ):
        # The route's mapping check owns the operator-facing message; this is
        # the defensive twin so serving never dispatches an unmapped model or
        # projects onto an unknown public id.
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        raise _forwarding_error(502, "invalid_upstream_response", GEMINI_MAPPING_LOST_MESSAGE)
    stored_base_url = payload.get("base_url")
    base_url = stored_base_url if isinstance(stored_base_url, str) and stored_base_url.strip() else None

    # The lease an in-flight refresh rotates against, and the terminal outcome
    # of the attempt that produced the returned result. Project discovery
    # stamps a verified project onto the lease, so the retried attempt reuses
    # the project instead of paying a second setup exchange, and the
    # compare-and-set rotation always guards the credential generation the
    # attempt ran against.
    attempt_lease_box: list[ServingLease] = [lease]
    attempt_outcome_box: list[GeminiStreamOutcome] = []

    async def _attempt(token: str) -> SourceResponsesStream | SourceResponsesCompletion:
        project, stamped = await _resolve_cloud_code_project(
            lease=attempt_lease_box[0],
            access_token=token,
            route=route,
            scheduler=scheduler,
            clock=clock,
        )
        attempt_lease_box[0] = stamped
        outcome = GeminiStreamOutcome()
        attempt_outcome_box[:] = [outcome]
        result = await _open_with_project(
            payload,
            access_token=token,
            project=project,
            route=route,
            upstream_model=upstream_model,
            public_model=public_model,
            base_url=base_url,
            streaming=streaming,
            scheduler=scheduler,
            clock=clock,
            outcome=outcome,
        )
        return result

    attempt_settler = _LeaseHealthSettler(serving_pool, lease)
    try:
        result = await _attempt(lease.credentials.access_token)
    except ModelSourceForwardingError as exc:
        if not (_is_credentials_rejection(exc) and lease.credentials.refresh_token):
            await attempt_settler.settle(_verdict_from_error_code(_error_code(exc.payload)), scheduler=scheduler)
            raise
        # One bounded refresh: a rejected short-lived access token says nothing
        # about the durable Google grant, so the first rejection settles
        # release-equivalently and the refresh decides the rest. Every phase
        # gets its own one-shot settler: the refresh outcome and the retry
        # outcome must each settle the lease exactly once.
        await attempt_settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        refresh_settler = _LeaseHealthSettler(serving_pool, lease)
        refreshed_lease, refreshed_token = await _refresh_google_credentials(
            serving_pool, attempt_lease_box[0], route, refresh_settler, scheduler=scheduler
        )
        attempt_lease_box[0] = refreshed_lease
        retry_settler = _LeaseHealthSettler(serving_pool, refreshed_lease)
        try:
            result = await _attempt(refreshed_token)
        except ModelSourceForwardingError as retried_exc:
            await retry_settler.settle(_verdict_from_error_code(_error_code(retried_exc.payload)), scheduler=scheduler)
            raise
        except BaseException:
            # Includes cancellation: a client that leaves during the retry
            # never demotes the account that was merely offered.
            await retry_settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
            raise
        return await _finish_attempt(
            result,
            retry_settler,
            attempt_outcome_box[0] if attempt_outcome_box else None,
            streaming=streaming,
            scheduler=scheduler,
        )
    except BaseException:
        # Includes cancellation: a client that leaves during the setup or open
        # never demotes the account that was merely offered. A mid-stream
        # departure after this point is settled by the stream's own wrapper.
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        raise
    return await _finish_attempt(
        result,
        attempt_settler,
        attempt_outcome_box[0] if attempt_outcome_box else None,
        streaming=streaming,
        scheduler=scheduler,
    )


async def _finish_attempt(
    result: SourceResponsesStream | SourceResponsesCompletion,
    settler: _LeaseHealthSettler,
    outcome: GeminiStreamOutcome | None,
    *,
    streaming: bool,
    scheduler: Scheduler,
) -> SourceResponsesStream | SourceResponsesCompletion:
    """Attach the one-shot settlement to the attempt's result.

    The streaming result settles through its own body wrapper (success
    terminal, content-filter verdict, mapped error or client departure); the
    non-streaming result has already succeeded end-to-end when this runs, so
    its projected status settles the lease here.
    """
    if streaming:
        if not isinstance(result, SourceResponsesStream):
            raise TypeError("gemini serving returned a completion for a streaming dispatch")
        return _with_gemini_health_settlement(result, settler, outcome, scheduler=scheduler)
    if not isinstance(result, SourceResponsesCompletion):
        raise TypeError("gemini serving returned a stream for a non-streaming dispatch")
    await settler.settle(_verdict_from_completion(result.payload), scheduler=scheduler)
    return result


async def open_gemini_source_stream(
    payload: Mapping[str, JsonValue],
    *,
    pool: ProviderServingPool | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> SourceResponsesStream:
    """Open one Gemini-owned source stream: account, egress, setup, health.

    Every pre-stream failure surfaces as a fixed :class:`ModelSourceForwardingError`
    -- a capability-refused payload answers its typed refusal before any
    account is acquired, an empty pool answers ``503 gemini_no_active_account``,
    an unusable or misconfigured egress route answers ``502
    model_source_unreachable``, unusable stored credentials answer ``502
    model_source_credentials_error``, an unverifiable Cloud Code project
    answers ``502 gemini_project_required``, and the adapter's own mapped
    rejections pass through unchanged -- and each settles the lease honestly
    before raising. On success the returned stream satisfies the
    ``SourceDispatch`` contract and settles the lease exactly once at its end.
    """
    result = await _open_gemini_source(payload, pool=pool, scheduler=scheduler, clock=clock, streaming=True)
    if not isinstance(result, SourceResponsesStream):
        raise TypeError("gemini serving returned a completion for a streaming dispatch")
    return result


async def open_gemini_source_completion(
    payload: Mapping[str, JsonValue],
    *,
    pool: ProviderServingPool | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> SourceResponsesCompletion:
    """Serve one non-streaming Gemini completion through native generation.

    The same pipeline as :func:`open_gemini_source_stream` (account, egress,
    project setup, the one bounded refresh and health settlement) with the
    native ``generateContent`` exchange projected into one complete Responses
    object. The lease settles exactly once before this returns.
    """
    result = await _open_gemini_source(payload, pool=pool, scheduler=scheduler, clock=clock, streaming=False)
    if not isinstance(result, SourceResponsesCompletion):
        raise TypeError("gemini serving returned a stream for a non-streaming dispatch")
    return result


__all__ = [
    "GEMINI_CREDENTIALS_UNUSABLE_CODE",
    "GEMINI_EGRESS_UNRESOLVED_CODE",
    "GEMINI_NO_ACTIVE_ACCOUNT_CODE",
    "GEMINI_PROJECT_REQUIRED_CODE",
    "GEMINI_SOURCE_UPSTREAM_TRANSPORT",
    "open_gemini_source_completion",
    "open_gemini_source_stream",
]
