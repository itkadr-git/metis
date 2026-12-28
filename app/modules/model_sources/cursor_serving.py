"""Cursor subscription account selection, native streaming and health settlement."""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
from typing import Final
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from app.core.clients.cursor import CursorClientError
from app.core.clients.cursor_agent_v1.config import open_agent_run
from app.core.clients.cursor_agent_v1.connect import ConnectEndStreamError, ConnectProtocolError, frame_connect
from app.core.clients.cursor_agent_v1.wire import CursorWireError, encode_run_request
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.crypto import TokenEncryptor
from app.core.types import JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute, resolve_upstream_route
from app.core.utils.shared_future import _await_cleanup_deferring_cancellation, _await_task_deferring_cancellation
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import CURSOR_PROVIDER
from app.modules.account_providers.errors import AccountProviderError
from app.modules.account_providers.serving import (
    ProviderServingPool,
    ServingAccountsBusy,
    ServingFailureKind,
    ServingOwner,
    ServingRoute,
    ServingSelection,
)
from app.modules.model_sources.cursor import prepare_cursor_run
from app.modules.model_sources.cursor_ownership import (
    CursorConversationScope,
    CursorOwnershipError,
    CursorOwnershipIndex,
    cursor_access_scope,
)
from app.modules.model_sources.cursor_projection import CursorProjectionError, CursorResponsesProjector
from app.modules.model_sources.cursor_runner import (
    CursorAgentRunner,
    CursorBidirectionalStream,
    CursorRunnerError,
    CursorRunnerTransportError,
)
from app.modules.model_sources.forwarding import (
    ERROR_MODEL_SOURCE_RESPONSE_INVALID,
    ERROR_MODEL_SOURCE_STREAM_TRUNCATED,
    ModelSourceForwardingError,
    SourceResponsesCompletion,
    SourceResponsesStream,
    SourceStreamTransport,
    SourceUsageHolder,
    source_stream_idle_seconds,
)
from app.modules.model_sources.grok_serving import DeferFailureHealth, _LeaseHealthSettler
from app.modules.model_sources.selection import cursor_source_allowed

logger = logging.getLogger(__name__)

CURSOR_SOURCE_UPSTREAM_TRANSPORT: Final[str] = "cursor_agent_v1_h2"
CURSOR_SOURCE_ROUTE_OPERATION: Final[str] = "cursor_agent_v1_source"
CURSOR_NO_ACTIVE_ACCOUNT_CODE: Final[str] = "cursor_no_active_account"
CURSOR_NO_ACTIVE_ACCOUNT_MESSAGE: Final[str] = (
    "No eligible Cursor account has confirmed this model. Check account status, inventory and client access."
)
_CURSOR_UPSTREAM_STATUS: Final = 200

_pool: ProviderServingPool | None = None
_ownership = CursorOwnershipIndex()


def _cursor_serving_pool() -> ProviderServingPool:
    global _pool
    if _pool is None:
        _pool = ProviderServingPool(SessionLocal, TokenEncryptor())
    return _pool


@dataclass(frozen=True, slots=True)
class CursorSourceResponsesStream(SourceResponsesStream):
    projector: CursorResponsesProjector = field(kw_only=True, repr=False, compare=False)


class _CursorHealthTransport(SourceStreamTransport):
    __slots__ = ("_holder", "_runner", "_settler", "_state")

    def __init__(
        self,
        runner: CursorAgentRunner,
        holder: SourceUsageHolder,
        settler: _LeaseHealthSettler,
        state: dict[str, object],
        *,
        scheduler: Scheduler,
    ) -> None:
        super().__init__(AsyncExitStack(), scheduler=scheduler)
        self._runner = runner
        self._holder = holder
        self._settler = settler
        self._state = state

    async def aclose(self) -> None:
        self._state["closing"] = True
        if self._close_task is None or self._close_task.done():
            self._close_task = self._scheduler.create_task(self._close_and_settle())
        await _await_task_deferring_cancellation(self._close_task)

    async def _close_and_settle(self) -> None:
        try:
            await self._runner.aclose()
        except (asyncio.CancelledError, GeneratorExit):
            raise
        except BaseException as exc:
            raise _mapped_exception(exc) from None
        failure_verdict = self._state.get("failure_verdict")
        if isinstance(failure_verdict, (str, ServingFailureKind)):
            verdict = failure_verdict
        else:
            verdict = "success" if self._holder.terminal_kind == "completed" else "release"
        await self._settler.settle(verdict, scheduler=self._scheduler)


async def _cursor_health_body(
    stream: SourceResponsesStream,
    settler: _LeaseHealthSettler,
    state: dict[str, object],
    *,
    scheduler: Scheduler,
) -> AsyncGenerator[bytes, None]:
    verdict: str | ServingFailureKind = "release"
    state["started"] = True
    try:
        async for chunk in stream.body:
            yield chunk
        if state["closing"]:
            verdict = "release"
        else:
            verdict = "success" if stream.usage_holder.terminal_kind == "completed" else ServingFailureKind.TRANSIENT
    except ModelSourceForwardingError as exc:
        verdict = _health_verdict(_payload_error_code(exc.payload))
        state["failure_verdict"] = verdict
        raise
    except (asyncio.CancelledError, GeneratorExit):
        verdict = "release"
        raise
    finally:
        primary_exception = sys.exc_info()[0] is not None
        cleanup_error = None
        try:
            await stream.aclose()
        except BaseException as exc:
            cleanup_error = exc
        if cleanup_error is None:
            if (failure := stream.usage_holder.terminal_failure) is not None:
                verdict = _health_verdict(failure.code)
            await settler.settle(verdict, scheduler=scheduler)
        elif not primary_exception:
            raise _mapped_exception(cleanup_error) from None


def _with_cursor_health(
    stream: SourceResponsesStream,
    runner: CursorAgentRunner,
    settler: _LeaseHealthSettler,
    state: dict[str, object],
    *,
    scheduler: Scheduler,
) -> SourceResponsesStream:
    body = _cursor_health_body(stream, settler, state, scheduler=scheduler)
    return SourceResponsesStream(
        body=body,
        usage_holder=stream.usage_holder,
        upstream_status_code=stream.upstream_status_code,
        transport=_CursorHealthTransport(runner, stream.usage_holder, settler, state, scheduler=scheduler),
    )


def _error(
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


def _lookup_unavailable() -> ModelSourceForwardingError:
    return _error(503, "model_source_lookup_unavailable", "Cursor account availability could not be verified.")


def _cursor_error(code: str, *, upstream_status_code: int | None = None) -> ModelSourceForwardingError:
    if code in {"unauthenticated", "permission_denied"}:
        return _error(
            502,
            "model_source_credentials_error",
            "The Cursor subscription credentials cannot be used for serving",
            upstream_status_code=upstream_status_code,
        )
    if code == "resource_exhausted":
        return _error(
            429,
            "cursor_rate_limited",
            "Cursor subscription rate limit was reached; retry later",
            upstream_status_code=upstream_status_code,
        )
    if code in {"transport_error", "unavailable", "deadline_exceeded"}:
        return _error(
            502,
            "model_source_unreachable",
            "Cursor Agent v1 transport failed before a complete response",
            upstream_status_code=upstream_status_code,
        )
    return _error(
        502,
        ERROR_MODEL_SOURCE_RESPONSE_INVALID,
        "Cursor Agent v1 returned an invalid or incomplete response",
        upstream_status_code=upstream_status_code,
    )


def _payload_error_code(payload: Mapping[str, JsonValue]) -> str | None:
    error = payload.get("error")
    if not isinstance(error, Mapping):
        return None
    code = error.get("code")
    return code if isinstance(code, str) else None


def _health_verdict(code: str | None) -> str | ServingFailureKind:
    if code == "model_source_credentials_error":
        return "auth_rejected"
    if code == "cursor_rate_limited":
        return ServingFailureKind.RATE_LIMITED
    if code == "model_source_unreachable":
        return ServingFailureKind.TRANSIENT
    return "release"


def _mapped_exception(
    exc: BaseException, *, upstream_status_code: int = _CURSOR_UPSTREAM_STATUS
) -> ModelSourceForwardingError:
    if isinstance(exc, ModelSourceForwardingError):
        return exc
    if isinstance(exc, ConnectEndStreamError):
        return _cursor_error(exc.code, upstream_status_code=upstream_status_code)
    if isinstance(exc, CursorClientError):
        return _cursor_error(exc.code, upstream_status_code=exc.status_code or upstream_status_code)
    if isinstance(exc, CursorRunnerTransportError):
        return _cursor_error("transport_error", upstream_status_code=upstream_status_code)
    if isinstance(exc, CursorOwnershipError):
        return _error(
            503,
            "cursor_conversation_changed",
            "Cursor conversation ownership changed before dispatch; submit a new request",
            upstream_status_code=upstream_status_code,
        )
    if isinstance(exc, CursorProjectionError):
        return _error(
            502,
            ERROR_MODEL_SOURCE_RESPONSE_INVALID,
            "Cursor output could not be represented as a Responses stream",
            upstream_status_code=upstream_status_code,
        )
    if isinstance(exc, (ConnectProtocolError, CursorRunnerError, CursorWireError)):
        return _cursor_error("invalid_response", upstream_status_code=upstream_status_code)
    return _error(
        502,
        "model_source_unreachable",
        "Cursor Agent v1 failed before a complete response",
        upstream_status_code=upstream_status_code,
    )


async def _finish_open_cleanup(
    exc: BaseException,
    native_stream: CursorBidirectionalStream | None,
    *,
    scheduler: Scheduler,
) -> BaseException | None:
    try:
        if native_stream is not None:
            await _await_cleanup_deferring_cancellation(native_stream.aclose(), scheduler=scheduler)
        elif (cleanup_task := getattr(exc, "cleanup_task", None)) is not None:
            await _await_cleanup_deferring_cancellation(cleanup_task, scheduler=scheduler)
    except BaseException as cleanup_error:
        return cleanup_error
    return None


async def open_cursor_source_stream(
    payload: Mapping[str, JsonValue],
    *,
    public_model: str,
    upstream_model: str,
    source_id: str,
    api_key_id: str,
    assigned_source_ids: set[str] | None,
    assigned_account_ids: set[str] | None,
    allowed_models: set[str] | None,
    enforced_model: str | None,
    client_session: str | None = None,
    required_owner: ServingOwner | None = None,
    on_route: Callable[[ServingRoute], None] | None = None,
    defer_failure_health: DeferFailureHealth | None = None,
    pool: ProviderServingPool | None = None,
    ownership: CursorOwnershipIndex | None = None,
    agent_opener: Callable[..., Awaitable[CursorBidirectionalStream]] = open_agent_run,
    route_resolver: Callable[..., Awaitable[ResolvedUpstreamRoute | None]] = resolve_upstream_route,
    scheduler: Scheduler = REAL_SCHEDULER,
    clock: Clock = REAL_CLOCK,
) -> CursorSourceResponsesStream:
    if (
        not cursor_source_allowed(source_id, assigned_source_ids)
        or (allowed_models is not None and public_model not in allowed_models)
        or (enforced_model is not None and enforced_model != public_model)
        or (assigned_account_ids is not None and not assigned_account_ids)
    ):
        raise _error(403, "model_source_forbidden", "The API key cannot use this Cursor source or model")
    holder = SourceUsageHolder()
    projector = CursorResponsesProjector(public_model, holder, clock=clock)
    prepared = prepare_cursor_run(payload, upstream_model=upstream_model, conversation_id="0" * 36)
    serving_pool = pool if pool is not None else _cursor_serving_pool()
    active_ownership = ownership if ownership is not None else _ownership
    selection = ServingSelection(
        upstream_model=upstream_model,
        exclusive=True,
        required_owner=required_owner,
        allowed_account_keys=frozenset(assigned_account_ids) if assigned_account_ids is not None else None,
    )
    try:
        lease = await serving_pool.acquire(CURSOR_PROVIDER, selection=selection)
    except ServingAccountsBusy:
        raise _error(503, "model_source_busy", "All eligible Cursor accounts are currently in use.") from None
    except SQLAlchemyError:
        raise _lookup_unavailable() from None
    except AccountProviderError:
        raise _error(502, "model_source_credentials_error", "The Cursor credentials cannot be decrypted") from None
    if lease is None:
        if required_owner is not None:
            raise _error(503, "cursor_owner_unavailable", "The required Cursor account is unavailable.")
        raise _error(503, CURSOR_NO_ACTIVE_ACCOUNT_CODE, CURSOR_NO_ACTIVE_ACCOUNT_MESSAGE)
    settler = _LeaseHealthSettler(serving_pool, lease, defer_failure_health=defer_failure_health)
    owner = ServingOwner.from_lease(lease)
    access_hash = cursor_access_scope(
        api_key_id=api_key_id,
        assigned_source_ids=assigned_source_ids,
        assigned_account_ids=assigned_account_ids,
        allowed_models=allowed_models,
        enforced_model=enforced_model,
        source_id=source_id,
        public_model=public_model,
        upstream_model=upstream_model,
        client_session=client_session,
    )

    async def require_grant() -> None:
        try:
            current = await serving_pool.lease_is_current(lease)
        except SQLAlchemyError:
            raise _lookup_unavailable() from None
        if not current or (required_owner is not None and required_owner != owner):
            raise _error(503, "cursor_account_changed", "Cursor account access changed before dispatch.")

    turn = None
    initial_run_claim = None
    native_stream = None
    try:
        if assigned_account_ids is not None and lease.account_key not in assigned_account_ids:
            raise _error(403, "model_source_forbidden", "The API key cannot use the selected Cursor account")
        turn = active_ownership.start(
            CursorConversationScope(
                access_hash=access_hash,
                source_id=source_id,
                public_model=public_model,
                upstream_model=upstream_model,
                owner=owner,
            )
        )
        async with SessionLocal() as session:
            route = await route_resolver(
                session,
                account_id=None,
                operation=CURSOR_SOURCE_ROUTE_OPERATION,
                scope="service",
            )
        await require_grant()
        if on_route is not None and lease.route is not None:
            on_route(lease.route)
        request = replace(prepared.request, conversation_id=active_ownership.conversation_id(turn))
        initial_body = frame_connect(encode_run_request(request))
        claim = uuid4().hex
        active_ownership.validate_run(
            turn, upstream_model=request.model, conversation_id=request.conversation_id, claim=claim
        )
        initial_run_claim = claim

        async def before_run() -> None:
            await require_grant()
            if not active_ownership.claim_is_current(turn, claim):
                raise CursorOwnershipError("Cursor turn changed during endpoint discovery")

        native_stream = await agent_opener(
            lease.credentials.access_token,
            body=initial_body,
            route=route,
            allow_direct_egress=route is None,
            before_run=before_run,
        )
        runner = CursorAgentRunner(
            native_stream,
            request,
            turn,
            active_ownership,
            initial_run_claim=initial_run_claim,
            scheduler=scheduler,
            idle_timeout_seconds=source_stream_idle_seconds(),
            max_pending_calls=prepared.max_pending_calls,
            park_after_function_call=True,
        )
    except BaseException as exc:
        cleanup_error = await _finish_open_cleanup(exc, native_stream, scheduler=scheduler)
        mapped = _mapped_exception(exc) if not isinstance(exc, asyncio.CancelledError) else None
        if turn is not None:
            try:
                active_ownership.abort(turn, claim=initial_run_claim)
            except CursorOwnershipError:
                pass
        if cleanup_error is not None:
            if mapped is None:
                raise
            raise mapped from None
        if mapped is None:
            await settler.settle("release", scheduler=scheduler)
            raise
        verdict = _health_verdict(_payload_error_code(mapped.payload)) if initial_run_claim is not None else "release"
        await settler.settle(verdict, scheduler=scheduler)
        raise mapped from None

    state: dict[str, object] = {"started": False, "closing": False, "failure_verdict": None}

    async def body() -> AsyncGenerator[bytes, None]:
        try:
            async for event in runner.events():
                for frame in projector.observe(event):
                    yield frame
        except (asyncio.CancelledError, GeneratorExit):
            raise
        except BaseException as exc:
            mapped = _mapped_exception(exc)
            state["failure_verdict"] = _health_verdict(_payload_error_code(mapped.payload))
            raise mapped from None
        finally:
            primary_exception = sys.exc_info()[0] is not None
            phase = None
            try:
                await _await_cleanup_deferring_cancellation(runner.aclose(), scheduler=scheduler)
            except BaseException as exc:
                phase = exc
            if phase is not None and not primary_exception and not isinstance(phase, asyncio.CancelledError):
                raise _mapped_exception(phase) from None

    stack = AsyncExitStack()
    stack.push_async_callback(runner.aclose)
    stream = SourceResponsesStream(
        body=body(),
        usage_holder=holder,
        upstream_status_code=_CURSOR_UPSTREAM_STATUS,
        transport=SourceStreamTransport(stack, scheduler=scheduler),
    )
    healthy = _with_cursor_health(stream, runner, settler, state, scheduler=scheduler)
    return CursorSourceResponsesStream(
        body=healthy.body,
        usage_holder=healthy.usage_holder,
        upstream_status_code=healthy.upstream_status_code,
        transport=healthy.transport,
        projector=projector,
    )


async def collect_cursor_source_completion(
    stream: CursorSourceResponsesStream,
    *,
    scheduler: Scheduler = REAL_SCHEDULER,
) -> SourceResponsesCompletion:
    try:
        async for _ in stream.body:
            pass
    finally:
        close = getattr(stream.body, "aclose", None)
        if close is not None:
            await _await_cleanup_deferring_cancellation(close(), scheduler=scheduler)
    terminal = stream.projector.terminal
    if terminal is None:
        raise _error(
            502,
            ERROR_MODEL_SOURCE_STREAM_TRUNCATED,
            "Cursor upstream closed the stream before a terminal response",
            upstream_status_code=stream.upstream_status_code,
        )
    if terminal.get("status") != "completed" or not isinstance(terminal.get("output"), list):
        raise _error(
            502,
            ERROR_MODEL_SOURCE_RESPONSE_INVALID,
            "Cursor upstream returned an invalid terminal response",
            upstream_status_code=stream.upstream_status_code,
        )
    return SourceResponsesCompletion(
        payload=dict(terminal),
        usage=stream.usage_holder.usage,
        timings=stream.usage_holder.timings,
        upstream_status_code=stream.upstream_status_code,
    )
