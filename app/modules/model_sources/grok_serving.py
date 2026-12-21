"""Serving-side opener for Grok-owned model sources (opt-in public slice).

The bridge between a selected ``grok_subscription`` model source and the
account machinery: this module acquires one ACTIVE Grok provider account
through :class:`~app.modules.account_providers.serving.ProviderServingPool`,
resolves the request's egress route, opens one adapted stream through
:func:`~app.modules.model_sources.grok.open_grok_responses_stream`, and
settles the lease's serving health exactly once at the end of the stream.

Egress follows the repository-wide serving policy: the resolved service
egress route (the default upstream proxy pool from the dashboard settings,
``scope="service"``) when upstream proxy routing is enabled, and the shared
pooled HTTP session only when the resolver returns ``None`` -- the same
``allow_direct_egress=route is None`` degradation every account-serving path
uses. Routing-enabled-but-broken configurations raise before any account is
used. Plaintext credentials exist only inside the acquired lease; nothing
here logs, stores or echoes a token, and every client-facing failure carries
a fixed, credential-safe message.

Health settlement is keyed on the upstream outcome and nothing else: a
success terminal credits the account, credential rejections move it to
``REAUTH_REQUIRED`` through the pool's conditional transition, rate-limit and
quota failures cool it down with the pool's own bounded backoff, transport
and deadline failures cool it as transient, and a client departure -- during
the open, before the body started, or mid-stream -- is release-equivalent and
never demotes an otherwise healthy account. A mapped error from the adapter
pre-open settles through the same table, so a rejected open both answers the
client and updates the pool honestly.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack
from typing import Final

from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.crypto import TokenEncryptor
from app.core.types import JsonValue
from app.core.upstream_proxy import resolve_upstream_route
from app.core.utils.shared_future import _await_cleanup_deferring_cancellation
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import GROK_PROVIDER
from app.modules.account_providers.errors import AccountProviderError
from app.modules.account_providers.serving import ProviderServingPool, ServingFailureKind, ServingLease
from app.modules.model_sources.forwarding import (
    ModelSourceForwardingError,
    SourceResponsesStream,
    SourceStreamTransport,
    SourceUsageHolder,
    source_stream_idle_seconds,
)
from app.modules.model_sources.grok import open_grok_responses_stream

logger = logging.getLogger(__name__)

# Request-log attribution for a Grok-owned dispatch; the request-log row is
# owned by ``SourceDispatch``, which reads this through the route.
GROK_SOURCE_UPSTREAM_TRANSPORT: Final[str] = "grok_cli_http"
# Resolver operation tag (diagnostics only; the resolver ignores its value).
GROK_SOURCE_ROUTE_OPERATION: Final[str] = "grok_responses_source"

# Fixed client-facing verdict for a pool that cannot serve right now.
GROK_NO_ACTIVE_ACCOUNT_CODE: Final[str] = "grok_no_active_account"
GROK_NO_ACTIVE_ACCOUNT_MESSAGE: Final[str] = (
    "No active Grok provider account is available to serve this request; add or reauthorize a Grok account"
)
# Fixed client-facing verdicts for egress and credential problems. Bodies and
# resolver reasons are never echoed: both can embed proxy credentials.
GROK_EGRESS_UNRESOLVED_CODE: Final[str] = "model_source_unreachable"
GROK_EGRESS_UNRESOLVED_MESSAGE: Final[str] = (
    "The Grok subscription source has no usable upstream egress route; check the upstream proxy settings"
)
GROK_CREDENTIALS_UNUSABLE_CODE: Final[str] = "model_source_credentials_error"
GROK_CREDENTIALS_UNUSABLE_MESSAGE: Final[str] = "The Grok subscription credentials cannot be used for serving"

# Health verdicts. ``ServingFailureKind`` members double as verdicts for the
# failure classes the pool itself defines, so a verdict is ``str |
# ServingFailureKind`` throughout.
_HEALTH_SUCCESS: Final[str] = "success"
_HEALTH_RELEASE: Final[str] = "release"
_HEALTH_AUTH_REJECTED: Final[str] = "auth_rejected"

# Mapped adapter error codes -> lease health. Credential rejections go through
# the pool's conditional ACTIVE -> REAUTH_REQUIRED transition; the quota and
# rate-limit classes cool the account down; every other upstream-side mapped
# failure (transport loss, deadline, non-SSE, protocol, oversize) is transient.
# Application failure terminals (``response.failed`` / ``error``) settle as
# plain releases: an upstream content or policy refusal is not a serving
# health signal.
_GROK_HEALTH_ERROR_VERDICTS: Final[Mapping[str, str | ServingFailureKind]] = {
    "model_source_credentials_error": _HEALTH_AUTH_REJECTED,
    "grok_rate_limited": ServingFailureKind.RATE_LIMITED,
    "grok_free_usage_exhausted": ServingFailureKind.QUOTA_EXHAUSTED,
    "grok_payment_required": ServingFailureKind.QUOTA_EXHAUSTED,
}
_GROK_HEALTH_DEFAULT_ERROR_VERDICT: Final[ServingFailureKind] = ServingFailureKind.TRANSIENT
_SUCCESS_TERMINAL_KINDS: Final[frozenset[str]] = frozenset({"completed", "incomplete"})

# Replica-local serving pool for the Grok provider. Rotation and cooldown
# tables are this object's memory, so one process shares one pool; tests
# substitute the attribute directly (``grok_serving._pool``) or pass a pool.
_pool: ProviderServingPool | None = None


def _grok_serving_pool() -> ProviderServingPool:
    global _pool
    if _pool is None:
        _pool = ProviderServingPool(SessionLocal, TokenEncryptor())
    return _pool


def _error_code(payload: Mapping[str, JsonValue]) -> str | None:
    error = payload.get("error")
    if not isinstance(error, Mapping):
        return None
    code = error.get("code")
    return code if isinstance(code, str) else None


def _forwarding_error(
    status_code: int,
    code: str,
    message: str,
    *,
    upstream_status_code: int | None = None,
) -> ModelSourceForwardingError:
    return ModelSourceForwardingError(
        status_code=status_code,
        payload={"error": {"message": message, "type": "upstream_error", "code": code}},
        upstream_status_code=upstream_status_code,
    )


def _verdict_from_error_code(code: str | None) -> str | ServingFailureKind:
    if code is None:
        return _GROK_HEALTH_DEFAULT_ERROR_VERDICT
    return _GROK_HEALTH_ERROR_VERDICTS.get(code, _GROK_HEALTH_DEFAULT_ERROR_VERDICT)


def _verdict_from_terminal(terminal_kind: str | None) -> str | ServingFailureKind:
    if terminal_kind in _SUCCESS_TERMINAL_KINDS:
        return _HEALTH_SUCCESS
    if terminal_kind is None:
        # The stream ended without a terminal: the upstream broke off
        # mid-answer (the adapter ends the body cleanly on truncation).
        return ServingFailureKind.TRANSIENT
    # A failure terminal the upstream itself sent: no serving-health signal.
    return _HEALTH_RELEASE


class _LeaseHealthSettler:
    """One acquired lease's health settlement, applied exactly once.

    Every close path -- normal end, mapped error, cancellation, a body that
    never started -- converges here, and the first call wins. A settlement
    failure is logged and swallowed: pool health must never break the stream
    teardown that still has a relay and a reservation to release.
    """

    __slots__ = ("_lease", "_pool", "_settled")

    def __init__(self, pool: ProviderServingPool, lease: ServingLease) -> None:
        self._pool = pool
        self._lease = lease
        self._settled = False

    async def settle(self, verdict: str | ServingFailureKind, *, scheduler: Scheduler) -> None:
        if self._settled:
            return
        self._settled = True
        lease = self._lease
        try:
            if verdict == _HEALTH_SUCCESS:
                self._pool.report_success(lease)
            elif verdict == _HEALTH_RELEASE:
                self._pool.release(lease)
            elif verdict == _HEALTH_AUTH_REJECTED:
                await _await_cleanup_deferring_cancellation(
                    self._pool.report_auth_rejected(lease),
                    scheduler=scheduler,
                )
            elif isinstance(verdict, ServingFailureKind):
                self._pool.report_failure(lease, verdict)
        except Exception:
            logger.warning(
                "grok_serving_health_settlement_failed account_key=%s",
                getattr(lease, "account_key", None),
                exc_info=True,
            )


async def _health_body(
    inner: AsyncIterator[bytes],
    holder: SourceUsageHolder,
    settler: _LeaseHealthSettler,
    state: dict[str, bool],
    *,
    scheduler: Scheduler,
    verdict_from_error_code: Callable[[str | None], str | ServingFailureKind] | None = None,
) -> AsyncIterator[bytes]:
    """Relay the adapted stream's frames, settling the lease exactly once.

    The verdict is fixed before any ``finally`` runs: a normal end reads the
    parser's terminal kind, a mapped adapter error reads the error code, and a
    client departure (cancellation or the ``GeneratorExit`` an early
    ``aclose()`` delivers) is release-equivalent. Settlement happens in
    ``finally`` so it cannot be skipped by any teardown order above this
    layer. ``verdict_from_error_code`` lets a sibling provider kind reuse the
    settlement machinery with its own error->health table (the Cursor
    subscription source); ``None`` keeps this module's Grok table.
    """
    verdicts = verdict_from_error_code if verdict_from_error_code is not None else _verdict_from_error_code
    verdict: str | ServingFailureKind = _HEALTH_RELEASE
    try:
        state["started"] = True
        async for chunk in inner:
            yield chunk
        verdict = _verdict_from_terminal(holder.terminal_kind)
    except ModelSourceForwardingError as exc:
        verdict = verdicts(_error_code(exc.payload))
        raise
    except (asyncio.CancelledError, GeneratorExit):
        verdict = _HEALTH_RELEASE
        raise
    finally:
        await settler.settle(verdict, scheduler=scheduler)


class _HealthSettlingTransport(SourceStreamTransport):
    """The adapted stream's release latch, plus the never-started settlement.

    ``aclose()`` on a never-started async generator skips its ``finally``, so
    the latch is the one close path a body that never ran still reaches: it
    settles the lease release-equivalently first, then releases the relay
    through the adapted stream's own latch. Both settles are idempotent, so a
    body that did start (settled by ``_health_body``) closes without a second
    health write.
    """

    __slots__ = ("_inner", "_settler", "_state")

    def __init__(
        self,
        inner: SourceStreamTransport,
        settler: _LeaseHealthSettler,
        state: dict[str, bool],
        *,
        scheduler: Scheduler,
    ) -> None:
        # The inherited latch owns an empty stack: the real relay release
        # delegates to the adapted stream's transport below.
        super().__init__(AsyncExitStack(), scheduler=scheduler)
        self._inner = inner
        self._settler = settler
        self._state = state

    async def aclose(self) -> None:
        try:
            if not self._state["started"]:
                # The body never ran (client left before the first write):
                # release-equivalent, no health effect.
                await self._settler.settle(_HEALTH_RELEASE, scheduler=self._scheduler)
        finally:
            await self._inner.aclose()


def _with_health_settlement(
    stream: SourceResponsesStream,
    settler: _LeaseHealthSettler,
    *,
    scheduler: Scheduler,
    verdict_from_error_code: Callable[[str | None], str | ServingFailureKind] | None = None,
) -> SourceResponsesStream:
    """Rebuild the adapted stream with the lease settlement attached.

    The body iterator settles from the stream's own outcome (terminal kind,
    mapped error, client departure); the transport latch covers the body that
    never started. The result is a plain ``SourceResponsesStream``, so the
    dispatch owner consumes it exactly like an OpenAI-compatible stream.
    ``verdict_from_error_code`` lets a sibling provider kind reuse the
    settlement machinery with its own error->health table; ``None`` keeps
    this module's Grok table.
    """
    state: dict[str, bool] = {"started": False}
    return SourceResponsesStream(
        body=_health_body(
            stream.body,
            stream.usage_holder,
            settler,
            state,
            scheduler=scheduler,
            verdict_from_error_code=verdict_from_error_code,
        ),
        usage_holder=stream.usage_holder,
        upstream_status_code=stream.upstream_status_code,
        transport=_HealthSettlingTransport(stream.transport, settler, state, scheduler=scheduler)
        if stream.transport is not None
        else None,
    )


async def open_grok_source_stream(
    payload: Mapping[str, JsonValue],
    *,
    pool: ProviderServingPool | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> SourceResponsesStream:
    """Open one Grok-owned source stream: account, egress, adapter, health.

    Every pre-stream failure surfaces as a fixed :class:`ModelSourceForwardingError`
    -- an empty pool answers ``503 grok_no_active_account``, an unusable or
    misconfigured egress route answers ``502 model_source_unreachable``,
    unusable stored credentials answer ``502 model_source_credentials_error``,
    and the adapter's own mapped rejections pass through unchanged -- and each
    settles the lease honestly before raising. On success the returned stream
    satisfies the ``SourceDispatch`` contract and settles the lease exactly
    once at its end.
    """
    serving_pool = pool if pool is not None else _grok_serving_pool()
    try:
        lease = await serving_pool.acquire(GROK_PROVIDER)
    except AccountProviderError:
        # Undecryptable stored credentials: the account cannot serve, and the
        # error text names identities only.
        raise _forwarding_error(502, GROK_CREDENTIALS_UNUSABLE_CODE, GROK_CREDENTIALS_UNUSABLE_MESSAGE) from None
    if lease is None:
        raise _forwarding_error(503, GROK_NO_ACTIVE_ACCOUNT_CODE, GROK_NO_ACTIVE_ACCOUNT_MESSAGE)
    settler = _LeaseHealthSettler(serving_pool, lease)
    try:
        async with SessionLocal() as session:
            route = await resolve_upstream_route(
                session,
                account_id=None,
                operation=GROK_SOURCE_ROUTE_OPERATION,
                scope="service",
            )
    except Exception:
        # Routing enabled but the pool unusable, or the settings store
        # unreadable: no account was contacted. Release-equivalent settlement.
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        raise _forwarding_error(502, GROK_EGRESS_UNRESOLVED_CODE, GROK_EGRESS_UNRESOLVED_MESSAGE) from None
    try:
        stream = await open_grok_responses_stream(
            payload,
            access_token=lease.credentials.access_token,
            route=route,
            allow_direct_egress=route is None,
            idle_timeout_seconds=source_stream_idle_seconds(),
            scheduler=scheduler,
            clock=clock,
        )
    except ModelSourceForwardingError as exc:
        await settler.settle(_verdict_from_error_code(_error_code(exc.payload)), scheduler=scheduler)
        raise
    except BaseException:
        # Includes cancellation: a client that leaves during the open never
        # demotes the account that was merely offered.
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        raise
    return _with_health_settlement(stream, settler, scheduler=scheduler)
