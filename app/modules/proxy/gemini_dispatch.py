"""One admitted dispatch per internal Gemini project turn."""

from __future__ import annotations

import logging
import math
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal

from fastapi import Request
from starlette.requests import ClientDisconnect

from app.core.clock import Clock
from app.core.openai.requests import ResponsesRequest
from app.core.usage.pricing import ModelPrice, UsageTokens, calculate_cost_microdollars_from_usage
from app.core.utils.shared_future import _await_cleanup_deferring_cancellation, _await_result_deferring_cancellation
from app.db.models import ModelSource, RequestKind
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import (
    ApiKeyInvalidError,
    ApiKeyRateLimitExceededError,
    ApiKeysService,
    ApiKeyUsageReservationData,
)
from app.modules.model_sources.forwarding import (
    ModelSourceForwardingError,
    SourceResponsesStream,
    SourceTerminalFailure,
    SourceUsage,
)
from app.modules.model_sources.gemini_source import GeminiProjectSource
from app.modules.model_sources.gemini_tools import GeminiToolTurn
from app.modules.model_sources.gemini_transport import (
    GEMINI_ACCESS_CHANGED,
    GEMINI_LOOKUP_UNAVAILABLE,
    GeminiApiAccess,
    GeminiExchange,
    gemini_error,
)
from app.modules.proxy.api_key_usage import estimate_api_key_request_usage
from app.modules.proxy.gemini_prefix import GEMINI_PREFIXES, GeminiPrefixObservation
from app.modules.proxy.source_admission import try_claim
from app.modules.proxy.source_dispatch import (
    CANCELLED_CLIENT_DISCONNECTED,
    ERROR_USAGE_SETTLEMENT_FAILED,
    SourceDispatch,
    relayed_frame_delivers_content,
)

_MISSING = SourceTerminalFailure(502, "usage_unavailable", "Gemini did not report required usage.")
_UNPRICED = SourceTerminalFailure(503, "pricing_unavailable", "Gemini project pricing is incomplete.")
_SETTLEMENT = SourceTerminalFailure(502, ERROR_USAGE_SETTLEMENT_FAILED, "Gemini usage settlement failed.")


async def settle_gemini_usage(
    owner: SourceDispatch, usage: SourceUsage | None, *, stream: bool, image_cost: Decimal | None = None
) -> SourceTerminalFailure | None:
    if not stream and usage is None and owner.reservation is not None:
        return _MISSING
    if not owner.use_catalog_rates:
        if image_cost is None and owner.reservation is not None and owner.reservation.has_cost_limit:
            return _UNPRICED
        owner.measured_cost_microdollars = image_cost
    if await owner.request.is_disconnected():
        raise ClientDisconnect()
    cancellation = await _await_cleanup_deferring_cancellation(
        owner.settle_or_release("success", usage), scheduler=owner.scheduler
    )
    if cancellation is not None:
        raise cancellation
    if owner.settlement_failed:
        return _SETTLEMENT
    if await owner.request.is_disconnected():
        raise ClientDisconnect()
    return None


async def observe_gemini_frames(
    owner: SourceDispatch, exchange: GeminiExchange, *, stream: bool
) -> AsyncGenerator[bytes, None]:
    owner.stream = SourceResponsesStream(exchange.frames, exchange.usage_holder, 200)
    async for frame in exchange.frames:
        if stream and not owner.content_delivered and relayed_frame_delivers_content(frame.decode()):
            owner.content_delivered = True
        if frame.startswith(b"event: response.completed\n") and isinstance(
            owner.tool_observation, GeminiPrefixObservation
        ):
            owner.tool_observation.completed = True
        yield frame


async def _finish(owner: SourceDispatch, error: ModelSourceForwardingError | None) -> None:
    if error is not None:
        await owner.finish_with_forwarding_error(error)
    elif owner.usage_holder is not None and owner.usage_holder.terminal_kind in ("completed", "incomplete"):
        await owner.finish(status="success")
    else:
        # A recorded provider failure takes priority over a subsequent close.
        await owner.finish(status="cancelled", error_code=CANCELLED_CLIENT_DISCONNECTED)


@asynccontextmanager
async def gemini_dispatch(
    project: GeminiProjectSource,
    downstream: Request,
    access: GeminiApiAccess,
    request: ResponsesRequest,
    turn: GeminiToolTurn,
    clock: Clock,
    *,
    warmup: bool = False,
) -> AsyncGenerator[SourceDispatch, None]:
    model = turn.scope.public_model
    body = turn.body
    budget = estimate_api_key_request_usage(request, upstream_payload=body)
    if turn.image_operation is not None and turn.image_rates is not None:
        budget = replace(budget, reserve_microdollars=turn.image_rates.reserve_microdollars)
    conversation = turn.scope.conversation_ref()
    try:
        observation = (
            None if warmup or turn.image_operation else GEMINI_PREFIXES.stage(body, key=conversation, clock=clock)
        )
    except Exception:
        logging.getLogger(__name__).warning("gemini_prefix_observation_unavailable")
        observation = None
    del body
    row = next(entry for entry in access.source.models if entry.model == model)
    price = ModelPrice(row.input_per_1m or 0, row.output_per_1m or 0, row.cached_input_per_1m)

    async def reserve() -> ApiKeyUsageReservationData | None:
        try:
            async with project.session_factory() as session:
                service = ApiKeysService(ApiKeysRepository(session))
                return await service.enforce_limits_for_request(
                    access.key.id, request_model=model, request_usage_budget=budget
                )
        except ApiKeyInvalidError:
            raise gemini_error(GEMINI_ACCESS_CHANGED) from None
        except ApiKeyRateLimitExceededError:
            raise gemini_error(SourceTerminalFailure(429, "rate_limit_exceeded", "Key limit reached.")) from None
        except Exception:
            raise gemini_error(GEMINI_LOOKUP_UNAVAILABLE) from None

    async def release(reservation: ApiKeyUsageReservationData) -> None:
        async with project.session_factory() as session:
            released = await ApiKeysService(ApiKeysRepository(session)).release_usage_reservation(
                reservation.reservation_id
            )
            if not released:
                raise RuntimeError("Gemini reservation release was not confirmed")

    async def settle(
        reservation: ApiKeyUsageReservationData,
        *,
        source: ModelSource,
        model: str,
        usage: SourceUsage | None,
        cost_usd_override: float | None = None,
    ) -> bool:
        confirmed = False
        if usage is not None and (cost_usd_override is not None or turn.image_operation is not None):
            try:
                if turn.image_operation is not None:
                    amount = owner.measured_cost_microdollars
                    debit = int(amount) if amount is not None else None
                else:
                    debit = calculate_cost_microdollars_from_usage(
                        UsageTokens(usage.input_tokens, usage.output_tokens, usage.cached_input_tokens), price
                    )
                async with project.session_factory() as session:
                    confirmed = await ApiKeysService(ApiKeysRepository(session)).finalize_usage_reservation(
                        reservation.reservation_id,
                        model=model,
                        input_tokens=usage.input_tokens,
                        output_tokens=usage.output_tokens,
                        cached_input_tokens=usage.cached_input_tokens,
                        unpriced=turn.image_operation is not None and debit is None,
                        cost_microdollars=debit,
                    )
            except Exception:
                raise RuntimeError("Gemini usage settlement failed") from None
        if not confirmed:
            await release(reservation)
        return confirmed

    claims = try_claim(access.source)
    if claims is None:
        raise gemini_error(SourceTerminalFailure(503, "model_source_busy", "Gemini source is busy."))
    try:
        owner = SourceDispatch(
            request=downstream,
            source=access.source,
            model=model,
            api_key=access.key,
            reservation=None,
            claims=claims,
            admission_budget=budget,
            requested_service_tier=request.service_tier,
            scheduler=project.scheduler,
            clock=clock,
            settle_reservation=settle,
            release_reservation=release,
            upstream_transport="gemini_api_http",
            log_session_factory=project.session_factory,
            log_conversation_ref=conversation,
            log_request_kind=RequestKind.WARMUP if warmup else RequestKind.NORMAL,
            use_catalog_rates=turn.image_operation is None,
        )
        owner.tool_observation = observation
        owner.reservation, cancellation = await _await_result_deferring_cancellation(
            reserve(), scheduler=owner.scheduler
        )
        claims.transfer_to(owner)
    finally:
        claims.release_if_unowned()

    error = None
    try:
        if cancellation is not None:
            raise cancellation
        if owner.reservation is not None and owner.reservation.has_cost_limit:
            if turn.image_operation:
                if turn.image_rates is None:
                    raise gemini_error(_UNPRICED)
            else:
                rates = (row.input_per_1m, row.output_per_1m, price.cached_input_per_1m or 0)
                if any(rate is None or not math.isfinite(rate) or rate < 0 for rate in rates):
                    raise gemini_error(_UNPRICED)
        if await downstream.is_disconnected():
            raise ClientDisconnect()
        yield owner
    except ModelSourceForwardingError as exc:
        error = exc
        raise
    finally:
        cancellation = await _await_cleanup_deferring_cancellation(_finish(owner, error), scheduler=owner.scheduler)
        if cancellation is not None:
            raise cancellation
