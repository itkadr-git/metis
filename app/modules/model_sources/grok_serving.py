"""Serving-side opener for Grok-owned model sources (opt-in public slice).

The bridge between a selected ``grok_subscription`` model source and the
account machinery: this module acquires one ACTIVE Grok provider account
through :class:`~app.modules.account_providers.serving.ProviderServingPool`,
resolves the egress route, rechecks the grant, opens one adapted stream through
:func:`~app.modules.model_sources.grok.open_grok_responses_stream`, and
settles the lease's serving health exactly once at the end of the stream.
JSON callers collect that same stream's final response under the dispatch
owner's disconnect watch.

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
and deadline failures cool it as transient. A disconnect before a failure is
observed is neutral. Open errors and structured terminals use the same table;
public dispatches settle the key before applying the failure verdict.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import AsyncExitStack
from typing import Final

from sqlalchemy.exc import SQLAlchemyError

from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.crypto import TokenEncryptor
from app.core.types import JsonValue
from app.core.upstream_proxy import resolve_upstream_route
from app.core.utils.json_guards import is_json_mapping
from app.core.utils.shared_future import _await_cleanup_deferring_cancellation
from app.core.utils.sse import parse_sse_data_json
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import GROK_PROVIDER
from app.modules.account_providers.errors import AccountProviderError
from app.modules.account_providers.serving import (
    ProviderServingPool,
    ServingAccountsBusy,
    ServingFailureKind,
    ServingLease,
    ServingOwner,
    ServingPreference,
    ServingRoute,
    ServingSelection,
)
from app.modules.model_sources.forwarding import (
    ERROR_MODEL_SOURCE_RESPONSE_FAILED,
    ERROR_MODEL_SOURCE_RESPONSE_INVALID,
    ERROR_MODEL_SOURCE_STREAM_TRUNCATED,
    ModelSourceForwardingError,
    SourceResponsesCompletion,
    SourceResponsesStream,
    SourceStreamTransport,
    source_stream_idle_seconds,
)
from app.modules.model_sources.grok import open_grok_responses_stream
from app.modules.model_sources.grok_ownership import GrokStateTurn
from app.modules.model_sources.grok_policy import GROK_CACHE_FIELDS, GrokSession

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
# Only recognized structured terminal failures use these verdicts. Unknown
# errors and content or policy refusals release the account without penalty.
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


def grok_lookup_unavailable() -> ModelSourceForwardingError:
    return _forwarding_error(503, "model_source_lookup_unavailable", "Grok account availability could not be verified.")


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
    # A terminal kind alone does not identify a serving-health failure.
    return _HEALTH_RELEASE


DeferFailureHealth = Callable[[Callable[[bool], Awaitable[None]]], None]


class _LeaseHealthSettler:
    """Latch one verdict. Public Grok failures keep their claim until key settlement.

    Other callers apply their verdict immediately. A later transport close
    cannot release a lease whose failure belongs to the dispatch owner.
    """

    __slots__ = ("_defer_failure_health", "_lease", "_pool", "_settled")

    def __init__(
        self, pool: ProviderServingPool, lease: ServingLease, *, defer_failure_health: DeferFailureHealth | None = None
    ) -> None:
        self._pool = pool
        self._lease = lease
        self._defer_failure_health = defer_failure_health
        self._settled = False

    async def settle(self, verdict: str | ServingFailureKind, *, scheduler: Scheduler) -> None:
        if self._settled:
            return
        self._settled = True
        defer, self._defer_failure_health = self._defer_failure_health, None
        if defer is not None and (verdict == _HEALTH_AUTH_REJECTED or isinstance(verdict, ServingFailureKind)):
            defer(lambda confirmed: self._apply(verdict if confirmed else _HEALTH_RELEASE, scheduler))
            return
        await self._apply(verdict, scheduler)

    async def _apply(self, verdict: str | ServingFailureKind, scheduler: Scheduler) -> None:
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
            logger.warning("grok_serving_health_settlement_failed")
            if verdict != _HEALTH_RELEASE:
                self._pool.release(lease)


async def _health_body(
    stream: SourceResponsesStream,
    settler: _LeaseHealthSettler,
    *,
    scheduler: Scheduler,
    verdict_from_error_code: Callable[[str | None], str | ServingFailureKind] | None = None,
) -> AsyncGenerator[bytes, None]:
    """Relay the adapted stream's frames, settling the lease exactly once.

    A normal end reads the terminal kind, an adapter error uses its code,
    and early closure is neutral unless a classified failure has already
    been observed. Cursor supplies its own error-to-health table.
    """
    verdicts = verdict_from_error_code if verdict_from_error_code is not None else _verdict_from_error_code
    verdict: str | ServingFailureKind = _HEALTH_RELEASE
    try:
        async for chunk in stream.body:
            yield chunk
        verdict = _verdict_from_terminal(stream.usage_holder.terminal_kind)
    except ModelSourceForwardingError as exc:
        verdict = verdicts(_error_code(exc.payload))
        raise
    except (asyncio.CancelledError, GeneratorExit):
        verdict = _HEALTH_RELEASE
        raise
    finally:
        try:
            # GeneratorExit can arrive while the adapter is suspended at yield.
            if verdict == _HEALTH_RELEASE:
                await stream.aclose()
        finally:
            # A consumer can close at the failure frame without requesting EOF.
            if (failure := stream.usage_holder.terminal_failure) is not None:
                verdict = verdicts(failure.code)
            await settler.settle(verdict, scheduler=scheduler)


class _HealthSettlingTransport(SourceStreamTransport):
    """The adapted stream's release latch, plus the never-started settlement.

    ``aclose()`` on a never-started async generator skips its ``finally``, so
    the transport closes the relay before returning a never-started lease.
    A started body settles its own verdict after relay teardown.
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
            await self._inner.aclose()
        finally:
            if not self._state["started"]:
                await self._settler.settle(_HEALTH_RELEASE, scheduler=self._scheduler)


def _with_health_settlement(
    stream: SourceResponsesStream,
    settler: _LeaseHealthSettler,
    *,
    scheduler: Scheduler,
    verdict_from_error_code: Callable[[str | None], str | ServingFailureKind] | None = None,
) -> SourceResponsesStream:
    """Share one close operation for normal, partial and never-started consumption."""
    body = _health_body(stream, settler, scheduler=scheduler, verdict_from_error_code=verdict_from_error_code)
    # LIFO: finalize a suspended body first. An unstarted generator skips its
    # finally, so the relay and lease need their own idempotent fallbacks.
    stack = AsyncExitStack()
    stack.push_async_callback(settler.settle, _HEALTH_RELEASE, scheduler=scheduler)
    stack.push_async_callback(stream.aclose)
    stack.push_async_callback(body.aclose)
    return SourceResponsesStream(
        body=body,
        usage_holder=stream.usage_holder,
        upstream_status_code=stream.upstream_status_code,
        transport=SourceStreamTransport(stack, scheduler=scheduler),
    )


def _serving_preference(conversation: GrokSession | None) -> ServingPreference | None:
    if conversation is None or conversation.preference_age_seconds is None:
        return None
    return ServingPreference(conversation.routing_key, conversation.preference_age_seconds)


async def open_grok_source_stream(
    payload: Mapping[str, JsonValue],
    *,
    public_model: str,
    conversation: GrokSession | None = None,
    state_turn: GrokStateTurn | None = None,
    required_owner: ServingOwner | None = None,
    on_route: Callable[[ServingRoute], None] | None = None,
    defer_failure_health: DeferFailureHealth | None = None,
    pool: ProviderServingPool | None = None,
    require_confirmed_model: bool = False,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> SourceResponsesStream:
    """Open one Grok-owned source stream: account, egress, adapter, health.

    Every pre-stream failure surfaces as a fixed :class:`ModelSourceForwardingError`
    -- a saturated pool answers ``503 model_source_busy``, an empty pool
    answers ``503 grok_no_active_account``, an ineligible required owner
    answers ``503 grok_owner_unavailable``, a stale grant or state binding
    answers ``503 grok_account_changed``, a store lookup failure answers
    ``503 model_source_lookup_unavailable``, a broken egress route answers
    ``502 model_source_unreachable``,
    unusable stored credentials answer ``502 model_source_credentials_error``,
    and the adapter's own mapped rejections pass through unchanged. Both
    open and stream failures hand their health update to the dispatch owner
    when present. Direct callers settle the lease immediately.
    """
    if state_turn is not None:
        if required_owner is not None:
            raise ValueError("An explicit Grok owner cannot be combined with a state turn")
        required_owner = state_turn.required_owner
    serving_pool = pool if pool is not None else _grok_serving_pool()
    model = payload.get("model")
    if not isinstance(model, str) or not model:
        raise _forwarding_error(503, GROK_NO_ACTIVE_ACCOUNT_CODE, GROK_NO_ACTIVE_ACCOUNT_MESSAGE)
    selection = ServingSelection(
        upstream_model=model if require_confirmed_model else None,
        exclusive=True,
        preference=_serving_preference(conversation),
        required_owner=required_owner,
    )
    wire_payload = {key: value for key, value in payload.items() if key not in GROK_CACHE_FIELDS}
    if conversation is not None:
        wire_payload["prompt_cache_key"] = conversation.cache_key
    try:
        lease = await serving_pool.acquire(GROK_PROVIDER, selection=selection)
    except ServingAccountsBusy:
        raise ModelSourceForwardingError(
            status_code=503,
            payload={
                "error": {
                    "message": "All eligible Grok accounts are currently in use. Try again shortly.",
                    "type": "upstream_error",
                    "code": "model_source_busy",
                }
            },
            retry_after="1",
        ) from None
    except SQLAlchemyError:
        raise grok_lookup_unavailable() from None
    except AccountProviderError:
        # Undecryptable stored credentials: the account cannot serve, and the
        # error text names identities only.
        raise _forwarding_error(502, GROK_CREDENTIALS_UNUSABLE_CODE, GROK_CREDENTIALS_UNUSABLE_MESSAGE) from None
    if lease is None:
        if selection.required_owner is not None:
            raise _forwarding_error(
                503, "grok_owner_unavailable", "The original Grok account is unavailable for this continuation."
            )
        raise _forwarding_error(503, GROK_NO_ACTIVE_ACCOUNT_CODE, GROK_NO_ACTIVE_ACCOUNT_MESSAGE)
    settler = _LeaseHealthSettler(serving_pool, lease, defer_failure_health=defer_failure_health)
    try:
        async with SessionLocal() as session:
            route = await resolve_upstream_route(
                session,
                account_id=None,
                operation=GROK_SOURCE_ROUTE_OPERATION,
                scope="service",
            )
    except asyncio.CancelledError:
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        raise
    except Exception:
        # Routing enabled but the pool unusable, or the settings store
        # unreadable: no account was contacted. Release-equivalent settlement.
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        raise _forwarding_error(502, GROK_EGRESS_UNRESOLVED_CODE, GROK_EGRESS_UNRESOLVED_MESSAGE) from None
    try:
        current = await serving_pool.lease_is_current(lease)
        if current and required_owner is not None:
            current = required_owner == ServingOwner.from_lease(lease)
        if current and state_turn is not None:
            state_turn.issuer = ServingOwner.from_lease(lease)
            current = state_turn.is_current()
    except asyncio.CancelledError:
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        raise
    except Exception:
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        raise grok_lookup_unavailable() from None
    if not current:
        await settler.settle(_HEALTH_RELEASE, scheduler=scheduler)
        raise _forwarding_error(
            503, "grok_account_changed", "Grok account access changed before dispatch. Submit a new request."
        )
    try:
        if on_route is not None and lease.route is not None:
            on_route(lease.route)
        stream = await open_grok_responses_stream(
            wire_payload,
            public_model=public_model,
            state_turn=state_turn,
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


async def collect_grok_source_completion(
    stream: SourceResponsesStream,
    *,
    scheduler: Scheduler = REAL_SCHEDULER,
) -> SourceResponsesCompletion:
    """Drain the owned relay and use only a completed or incomplete terminal.

    SourceDispatch holds the transport latch throughout collection. The body
    must run to EOF for its health verdict, or close on an early exit.
    """
    holder = stream.usage_holder
    terminal: dict[str, JsonValue] | None = None
    try:
        async for frame in stream.body:
            # The Grok adapter feeds the usage parser before yielding each whole event.
            if holder.terminal_kind in _SUCCESS_TERMINAL_KINDS:
                terminal = parse_sse_data_json(frame.decode("utf-8"))
    finally:
        close = getattr(stream.body, "aclose", None)
        if close is not None:
            await _await_cleanup_deferring_cancellation(close(), scheduler=scheduler)

    if holder.terminal_kind is None:
        raise _forwarding_error(
            502,
            ERROR_MODEL_SOURCE_STREAM_TRUNCATED,
            "Grok upstream closed the stream before a terminal event",
            upstream_status_code=stream.upstream_status_code,
        )
    if (failure := holder.terminal_failure) is not None:
        raise _forwarding_error(
            failure.status_code, failure.code, failure.message, upstream_status_code=stream.upstream_status_code
        )
    if holder.terminal_kind not in _SUCCESS_TERMINAL_KINDS:
        raise _forwarding_error(
            502,
            ERROR_MODEL_SOURCE_RESPONSE_FAILED,
            "Grok upstream failed to produce a response",
            upstream_status_code=stream.upstream_status_code,
        )
    response = terminal.get("response") if terminal is not None else None
    if (
        not is_json_mapping(response)
        or not isinstance(response_id := response.get("id"), str)
        or not response_id.strip()
        or response.get("object", "response") != "response"
        or response.get("status") != holder.terminal_kind
        or response.get("error") is not None
        or not isinstance(response.get("output"), list)
    ):
        raise _forwarding_error(
            502,
            ERROR_MODEL_SOURCE_RESPONSE_INVALID,
            "Grok upstream returned an invalid terminal response",
            upstream_status_code=stream.upstream_status_code,
        )
    return SourceResponsesCompletion(
        payload=dict(response),
        usage=holder.usage,
        timings=holder.timings,
        upstream_status_code=stream.upstream_status_code,
    )
