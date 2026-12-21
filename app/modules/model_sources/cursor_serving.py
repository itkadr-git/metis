"""Serving-side opener for Cursor-owned model sources (subscription slice).

The bridge between a selected ``cursor_subscription`` model source and the
account machinery: this module acquires one ACTIVE Cursor provider account
through :class:`~app.modules.account_providers.serving.ProviderServingPool`,
resolves the request's egress route, opens one adapted stream (or a
synthesized non-streaming completion) through
:mod:`app.modules.model_sources.cursor`, and settles the lease's serving
health exactly once at the end of the stream -- reusing the Grok source's
settlement machinery verbatim (one pool abstraction, one settler, one latch),
with this kind's own error-to-health table.

Egress follows the repository-wide serving policy: the resolved service
egress route (the default upstream proxy pool from the dashboard settings,
``scope="service"``) when upstream proxy routing is enabled, and direct
native egress only when the resolver returns ``None`` -- the same
``allow_direct_egress=route is None`` degradation every account-serving path
uses. Routing-enabled-but-broken configurations raise before any account is
used. Plaintext credentials exist only inside the acquired lease; nothing
here logs, stores or echoes a token, and every client-facing failure carries
a fixed, credential-safe message.

Credential refresh is one bounded exchange, not a retry loop: when the
stored access token is rejected upstream (401/``unauthenticated``) and the
lease carries the durable refresh credential (the operator's user API key,
preserved at onboarding), the module exchanges it exactly once through
:func:`~app.core.clients.cursor.exchange_user_api_key` and retries the open
once with the minted token. The first rejection settles release-equivalently
-- an expired short-lived token says nothing about the durable credential --
while an exchange failure or a second rejection settles ``REAUTH_REQUIRED``.
The minted token stays in memory for this request only: the Cursor exchange
yields no upstream expiry fact, so
:meth:`ProviderServingPool.persist_rotation` (which requires a datetime) is
deliberately not called and nothing fabricated is persisted; every request
with an expired stored token pays its own exchange until re-onboarding.

Health settlement is keyed on the upstream outcome and nothing else: a
success terminal credits the account, credential rejections move it to
``REAUTH_REQUIRED`` through the pool's conditional transition, an upstream
rate limit cools it down with the pool's own bounded backoff, an interactive
capability refusal and the request-shape refusals are application verdicts
and settle as plain releases, and transport, deadline, truncation and
protocol failures cool it as transient. A client departure -- during the
open, before the body started, or mid-stream -- is release-equivalent and
never demotes an otherwise healthy account. A mapped error from the adapter
pre-open settles through the same table, so a rejected open both answers the
client and updates the pool honestly.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Mapping
from typing import Final

from app.core.clients.cursor import exchange_user_api_key
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.crypto import TokenEncryptor
from app.core.types import JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute, resolve_upstream_route
from app.core.utils.json_guards import is_json_mapping
from app.core.utils.sse import extract_sse_data
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import CURSOR_PROVIDER
from app.modules.account_providers.errors import AccountProviderError
from app.modules.account_providers.serving import ProviderServingPool, ServingFailureKind, ServingLease
from app.modules.model_sources.cursor import (
    cursor_source_payload_refusal,
    open_cursor_responses_stream,
)
from app.modules.model_sources.forwarding import (
    ModelSourceForwardingError,
    SourceResponsesCompletion,
    SourceResponsesStream,
    SourceUsageHolder,
    source_stream_idle_seconds,
)
from app.modules.model_sources.grok_serving import (
    _HEALTH_AUTH_REJECTED,
    _HEALTH_RELEASE,
    _error_code,
    _forwarding_error,
    _LeaseHealthSettler,
    _with_health_settlement,
)

logger = logging.getLogger(__name__)

# Request-log attribution for a Cursor-owned dispatch; the request-log row is
# owned by ``SourceDispatch``, which reads this through the route.
CURSOR_SOURCE_UPSTREAM_TRANSPORT: Final[str] = "cursor_agent_http"
# Resolver operation tag (diagnostics only; the resolver ignores its value).
CURSOR_SOURCE_ROUTE_OPERATION: Final[str] = "cursor_agent_source"

# Fixed client-facing verdict for a pool that cannot serve right now.
CURSOR_NO_ACTIVE_ACCOUNT_CODE: Final[str] = "cursor_no_active_account"
CURSOR_NO_ACTIVE_ACCOUNT_MESSAGE: Final[str] = (
    "No active Cursor provider account is available to serve this request; add or reauthorize a Cursor account"
)
# Fixed client-facing verdicts for egress and credential problems. Bodies and
# resolver reasons are never echoed: both can embed proxy credentials.
CURSOR_EGRESS_UNRESOLVED_CODE: Final[str] = "model_source_unreachable"
CURSOR_EGRESS_UNRESOLVED_MESSAGE: Final[str] = (
    "The Cursor subscription source has no usable upstream egress route; check the upstream proxy settings"
)
CURSOR_CREDENTIALS_UNUSABLE_CODE: Final[str] = "model_source_credentials_error"
CURSOR_CREDENTIALS_UNUSABLE_MESSAGE: Final[str] = "The Cursor subscription credentials cannot be used for serving"

# Mapped adapter error codes -> lease health. Credential rejections go through
# the pool's conditional ACTIVE -> REAUTH_REQUIRED transition; the upstream
# rate-limit class cools the account down; an interactive capability refusal
# and the request-shape refusals are application verdicts (release); every
# other upstream-side mapped failure (transport loss, deadline, truncation,
# protocol, oversize) is transient. Success terminals settle as success.
_CURSOR_HEALTH_ERROR_VERDICTS: Final[Mapping[str, str | ServingFailureKind]] = {
    "model_source_credentials_error": _HEALTH_AUTH_REJECTED,
    "cursor_rate_limited": ServingFailureKind.RATE_LIMITED,
    "cursor_interaction_unsupported": _HEALTH_RELEASE,
    "model_source_history_unsupported": _HEALTH_RELEASE,
    "model_source_tools_unsupported": _HEALTH_RELEASE,
    "model_source_system_prompt_unsupported": _HEALTH_RELEASE,
    "model_source_continuity_unsupported": _HEALTH_RELEASE,
    "model_source_invalid_request": _HEALTH_RELEASE,
}
_CURSOR_HEALTH_DEFAULT_ERROR_VERDICT: Final[ServingFailureKind] = ServingFailureKind.TRANSIENT
_SUCCESS_TERMINAL_EVENT_TYPE: Final[str] = "response.completed"

# Replica-local serving pool for the Cursor provider. Rotation and cooldown
# tables are this object's memory, so one process shares one pool; tests
# substitute the attribute directly (``cursor_serving._pool``) or pass a pool.
_pool: ProviderServingPool | None = None


def _cursor_serving_pool() -> ProviderServingPool:
    global _pool
    if _pool is None:
        _pool = ProviderServingPool(SessionLocal, TokenEncryptor())
    return _pool


def _verdict_from_error_code(code: str | None) -> str | ServingFailureKind:
    if code is None:
        return _CURSOR_HEALTH_DEFAULT_ERROR_VERDICT
    return _CURSOR_HEALTH_ERROR_VERDICTS.get(code, _CURSOR_HEALTH_DEFAULT_ERROR_VERDICT)


def _is_credentials_rejection(exc: ModelSourceForwardingError) -> bool:
    return _error_code(exc.payload) == CURSOR_CREDENTIALS_UNUSABLE_CODE


async def _open_attempt(
    payload: Mapping[str, JsonValue],
    *,
    access_token: str,
    model: str,
    route: ResolvedUpstreamRoute | None,
    scheduler: Scheduler,
    clock: Clock,
) -> SourceResponsesStream:
    """One adapted open with this request's token; mapped failures propagate.

    The source row's ``base_url`` overrides the pinned Cursor API host when
    the operator stored one; absent, the transport's pinned host applies.
    """
    stored_base_url = payload.get("base_url")
    return await open_cursor_responses_stream(
        payload,
        access_token=access_token,
        model=model,
        route=route,
        allow_direct_egress=route is None,
        base_url=stored_base_url if isinstance(stored_base_url, str) and stored_base_url.strip() else None,
        idle_timeout_seconds=source_stream_idle_seconds(),
        scheduler=scheduler,
        clock=clock,
    )


async def _exchange_refresh_credential(
    lease: ServingLease,
    route: ResolvedUpstreamRoute | None,
    settler: _LeaseHealthSettler,
    *,
    scheduler: Scheduler,
) -> str:
    """One exchange of the durable refresh credential; failure settles ``REAUTH_REQUIRED``.

    The durable user API key travels only as the exchange's in-flight
    argument; a rejected exchange (any client-side failure class) demotes the
    account through the pool's conditional transition and surfaces the fixed
    credential-safe error. Exception text is never echoed: only its type is
    logged.
    """
    try:
        exchanged = await exchange_user_api_key(
            lease.credentials.refresh_token or "",
            route=route,
            allow_direct_egress=route is None,
        )
    except Exception as exc:
        logger.warning(
            "cursor_serving_credential_exchange_failed account_key=%s exception_type=%s",
            lease.account_key,
            type(exc).__name__,
        )
        await settler.settle(_HEALTH_AUTH_REJECTED, scheduler=scheduler)
        raise _forwarding_error(
            502,
            CURSOR_CREDENTIALS_UNUSABLE_CODE,
            CURSOR_CREDENTIALS_UNUSABLE_MESSAGE,
        ) from None
    return exchanged.access_token


async def open_cursor_source_stream(
    payload: Mapping[str, JsonValue],
    *,
    pool: ProviderServingPool | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> SourceResponsesStream:
    """Open one Cursor-owned source stream: account, egress, adapter, health.

    Every pre-stream failure surfaces as a fixed
    :class:`ModelSourceForwardingError` -- a capability-refused payload
    answers its typed refusal before any account is acquired, an empty pool
    answers ``503 cursor_no_active_account``, an unusable or misconfigured
    egress route answers ``502 model_source_unreachable``, unusable stored
    credentials answer ``502 model_source_credentials_error``, and the
    adapter's own mapped rejections pass through unchanged -- and each
    settles the lease honestly before raising. On success the returned stream
    satisfies the ``SourceDispatch`` contract and settles the lease exactly
    once at its end.
    """
    refusal = cursor_source_payload_refusal(payload)
    if refusal is not None:
        raise refusal
    serving_pool = pool if pool is not None else _cursor_serving_pool()
    try:
        lease = await serving_pool.acquire(CURSOR_PROVIDER)
    except AccountProviderError:
        # Undecryptable stored credentials: the account cannot serve, and the
        # error text names identities only.
        raise _forwarding_error(
            502,
            CURSOR_CREDENTIALS_UNUSABLE_CODE,
            CURSOR_CREDENTIALS_UNUSABLE_MESSAGE,
        ) from None
    if lease is None:
        raise _forwarding_error(503, CURSOR_NO_ACTIVE_ACCOUNT_CODE, CURSOR_NO_ACTIVE_ACCOUNT_MESSAGE)
    settler = _LeaseHealthSettler(serving_pool, lease)
    try:
        async with SessionLocal() as session:
            route = await resolve_upstream_route(
                session,
                account_id=None,
                operation=CURSOR_SOURCE_ROUTE_OPERATION,
                scope="service",
            )
    except Exception:
        # Routing enabled but the pool unusable, or the settings store
        # unreadable: no account was contacted. Release-equivalent settlement.
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        raise _forwarding_error(
            502,
            CURSOR_EGRESS_UNRESOLVED_CODE,
            CURSOR_EGRESS_UNRESOLVED_MESSAGE,
        ) from None
    model_value = payload.get("model")
    if not isinstance(model_value, str) or not model_value.strip():
        # The route's mapping check owns the operator-facing message; this is
        # the defensive twin so serving never dispatches an unmapped model.
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        raise _forwarding_error(
            502,
            "invalid_upstream_response",
            "The Cursor subscription source lost its upstream model mapping; set upstream_model on the source model",
        )
    try:
        stream = await _open_attempt(
            payload,
            access_token=lease.credentials.access_token,
            model=model_value,
            route=route,
            scheduler=scheduler,
            clock=clock,
        )
    except ModelSourceForwardingError as exc:
        if not (_is_credentials_rejection(exc) and lease.credentials.refresh_token):
            await settler.settle(_verdict_from_error_code(_error_code(exc.payload)), scheduler=scheduler)
            raise
        # One bounded refresh: an expired short-lived token says nothing
        # about the durable credential, so the first attempt settles
        # release-equivalently and the exchange decides the rest. Every
        # attempt gets its own one-shot settler: the exchange failure and the
        # retry outcome must each settle the lease exactly once.
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        exchange_settler = _LeaseHealthSettler(serving_pool, lease)
        refreshed_token = await _exchange_refresh_credential(lease, route, exchange_settler, scheduler=scheduler)
        settler = _LeaseHealthSettler(serving_pool, lease)
        try:
            stream = await _open_attempt(
                payload,
                access_token=refreshed_token,
                model=model_value,
                route=route,
                scheduler=scheduler,
                clock=clock,
            )
        except ModelSourceForwardingError as retried_exc:
            await settler.settle(_verdict_from_error_code(_error_code(retried_exc.payload)), scheduler=scheduler)
            raise
        except BaseException:
            # Includes cancellation: a client that leaves during the retry
            # open never demotes the account that was merely offered.
            await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
            raise
    except BaseException:
        # Includes cancellation: a client that leaves during the open never
        # demotes the account that was merely offered.
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        raise
    return _with_health_settlement(
        stream,
        settler,
        scheduler=scheduler,
        verdict_from_error_code=_verdict_from_error_code,
    )


async def open_cursor_source_completion(
    payload: Mapping[str, JsonValue],
    *,
    pool: ProviderServingPool | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> SourceResponsesCompletion:
    """Serve one non-streaming Cursor completion from the adapted stream.

    Opens the same pipeline as :func:`open_cursor_source_stream` (account,
    egress, refresh, health) and aggregates the projected frames into the
    one Responses object the ``response.completed`` terminal carries; the
    usage comes from the stream's holder, parsed from the same terminal.
    A stream that ends without a terminal (truncation) fails as
    ``invalid_upstream_response`` instead of answering a partial answer as a
    complete one. The stream's health settles through its own body wrapper,
    exactly like the streaming path.
    """
    stream = await open_cursor_source_stream(payload, pool=pool, scheduler=scheduler, clock=clock)
    completed_response: dict[str, JsonValue] | None = None
    buffer = ""
    try:
        body: AsyncIterator[bytes] = stream.body
        async for chunk in body:
            buffer += chunk.decode("utf-8", errors="replace")
            while "\n\n" in buffer:
                frame, buffer = buffer.split("\n\n", 1)
                data = extract_sse_data(frame)
                if data is None:
                    continue
                try:
                    event = json.loads(data)
                except ValueError:
                    continue
                if not isinstance(event, dict) or event.get("type") != _SUCCESS_TERMINAL_EVENT_TYPE:
                    continue
                response = event.get("response")
                if is_json_mapping(response):
                    completed_response = dict(response)
        if completed_response is None:
            raise _forwarding_error(
                502,
                "invalid_upstream_response",
                "Cursor upstream closed the stream before completing the response",
                upstream_status_code=stream.upstream_status_code,
            )
        usage: SourceUsageHolder = stream.usage_holder
        return SourceResponsesCompletion(
            payload=completed_response,
            usage=usage.usage,
            timings=None,
            upstream_status_code=stream.upstream_status_code,
        )
    finally:
        await stream.aclose()
