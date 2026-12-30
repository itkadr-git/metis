"""Dashboard API for owner-scoped Copilot SDK sessions."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field

from app.core.auth.dashboard_access import DashboardPrincipal
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_write_access,
    set_dashboard_error_format,
    validate_dashboard_session,
)
from app.core.exceptions import DashboardPermissionError
from app.db.models import CopilotSessionRecord
from app.modules.account_providers.copilot_sessions import (
    CopilotOwnerUsageResult,
    CopilotSessionManager,
    CopilotTurnResult,
    CopilotUsageSnapshot,
)
from app.modules.account_providers.schemas import DashboardModel
from app.modules.proxy.schemas import ModelListItem, ModelListResponse

router = APIRouter(
    prefix="/api/provider-accounts/copilot",
    dependencies=[
        Depends(set_dashboard_error_format),
        Depends(validate_dashboard_session),
        Depends(require_dashboard_write_access),
    ],
)


class CopilotCreateSessionRequest(DashboardModel, extra="forbid", validate_by_name=False):
    account_key: str = Field(min_length=1, max_length=512)
    model: str = Field(min_length=1, max_length=255)


class CopilotSessionResponse(DashboardModel):
    session_id: str
    model: str
    status: str
    turn_count: int


class CopilotUsageResponse(DashboardModel):
    input_tokens: int | None
    output_tokens: int | None
    cache_read_tokens: int | None
    cache_write_tokens: int | None
    premium_request_cost: float | None
    total_nano_aiu: float | None


class CopilotSessionUsageResponse(CopilotUsageResponse):
    session_id: str
    model: str
    state: str
    turn_count: int
    created_at: datetime
    last_used_at: datetime | None
    usage_recorded_at: datetime | None
    last_error: str | None


class CopilotOwnerUsageResponse(CopilotUsageResponse):
    account_key: str
    session_count: int
    turn_count: int
    sessions: list[CopilotSessionUsageResponse]


class CopilotTurnRequest(DashboardModel, extra="forbid", validate_by_name=False):
    prompt: str = Field(min_length=1, max_length=100_000)


class CopilotTurnResponse(CopilotSessionResponse):
    content: str
    usage: CopilotUsageResponse | None = Field(default=None, exclude_if=lambda value: value is None)
    usage_error: str | None = Field(default=None, exclude_if=lambda value: value is None)


def _owner(principal: DashboardPrincipal) -> str:
    if principal.user_id is None:
        raise DashboardPermissionError(
            "Copilot sessions require a dashboard user", code="copilot_dashboard_user_required"
        )
    return principal.user_id


def _manager(request: Request) -> CopilotSessionManager:
    return request.app.state.copilot_session_manager


def _usage_response(snapshot: CopilotUsageSnapshot) -> CopilotUsageResponse:
    return CopilotUsageResponse(
        input_tokens=snapshot.input_tokens,
        output_tokens=snapshot.output_tokens,
        cache_read_tokens=snapshot.cache_read_tokens,
        cache_write_tokens=snapshot.cache_write_tokens,
        premium_request_cost=snapshot.premium_request_cost,
        total_nano_aiu=snapshot.total_nano_aiu,
    )


def _session_usage(record: CopilotSessionRecord) -> CopilotSessionUsageResponse:
    return CopilotSessionUsageResponse(
        session_id=record.id,
        model=record.model,
        state=record.state,
        turn_count=record.turn_count,
        created_at=record.created_at,
        last_used_at=record.last_used_at,
        usage_recorded_at=record.usage_recorded_at,
        last_error=record.last_error,
        input_tokens=record.input_tokens,
        output_tokens=record.output_tokens,
        cache_read_tokens=record.cache_read_tokens,
        cache_write_tokens=record.cache_write_tokens,
        premium_request_cost=record.premium_request_cost,
        total_nano_aiu=record.total_nano_aiu,
    )


def _sum_known(records: tuple[CopilotSessionRecord, ...], attribute: str) -> int | float | None:
    values = [value for record in records if (value := getattr(record, attribute)) is not None]
    return sum(values) if values else None


@router.post("/sessions", response_model=CopilotSessionResponse)
async def create_copilot_session(
    payload: CopilotCreateSessionRequest,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
) -> CopilotSessionResponse:
    record = await _manager(request).create(payload.account_key, _owner(principal), payload.model)
    return CopilotSessionResponse(
        session_id=record.id, model=record.model, status=record.state, turn_count=record.turn_count
    )


@router.post("/sessions/{session_id}/turns", response_model=CopilotTurnResponse)
async def send_copilot_turn(
    session_id: str,
    payload: CopilotTurnRequest,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
) -> CopilotTurnResponse:
    result: CopilotTurnResult = await _manager(request).turn(session_id, _owner(principal), payload.prompt)
    return CopilotTurnResponse(
        session_id=result.session_id,
        model=result.model,
        status="completed",
        turn_count=result.turn_count,
        content=result.content,
        usage=_usage_response(result.usage) if result.usage is not None else None,
        usage_error=result.usage_error,
    )


@router.post("/sessions/{session_id}/cancel", response_model=CopilotSessionResponse)
async def cancel_copilot_session(
    session_id: str,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
) -> CopilotSessionResponse:
    record = await _manager(request).cancel(session_id, _owner(principal))
    return CopilotSessionResponse(
        session_id=record.id, model=record.model, status=record.state, turn_count=record.turn_count
    )


@router.get("/models", response_model=ModelListResponse)
async def list_copilot_models(
    request: Request,
    account_key: str = Query(alias="accountKey", min_length=1, max_length=512),
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
) -> ModelListResponse:
    models = await _manager(request).list_models(account_key, _owner(principal))
    return ModelListResponse(
        data=[ModelListItem(id=model.id, created=1, owned_by="github_copilot") for model in models]
    )


@router.get("/usage", response_model=CopilotOwnerUsageResponse)
async def get_copilot_usage(
    request: Request,
    account_key: str = Query(alias="accountKey", min_length=1, max_length=512),
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
) -> CopilotOwnerUsageResponse:
    result: CopilotOwnerUsageResult = await _manager(request).usage(account_key, _owner(principal))
    records = result.sessions
    return CopilotOwnerUsageResponse(
        account_key=result.account_key,
        session_count=len(records),
        turn_count=sum(record.turn_count for record in records),
        sessions=[_session_usage(record) for record in records],
        input_tokens=_sum_known(records, "input_tokens"),
        output_tokens=_sum_known(records, "output_tokens"),
        cache_read_tokens=_sum_known(records, "cache_read_tokens"),
        cache_write_tokens=_sum_known(records, "cache_write_tokens"),
        premium_request_cost=_sum_known(records, "premium_request_cost"),
        total_nano_aiu=_sum_known(records, "total_nano_aiu"),
    )
