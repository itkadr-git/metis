"""Dashboard API for owner-scoped Copilot SDK sessions."""

from __future__ import annotations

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
from app.modules.account_providers.copilot_sessions import CopilotSessionManager, CopilotTurnResult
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


class CopilotTurnRequest(DashboardModel, extra="forbid", validate_by_name=False):
    prompt: str = Field(min_length=1, max_length=100_000)


class CopilotTurnResponse(CopilotSessionResponse):
    content: str


def _owner(principal: DashboardPrincipal) -> str:
    if principal.user_id is None:
        raise DashboardPermissionError(
            "Copilot sessions require a dashboard user", code="copilot_dashboard_user_required"
        )
    return principal.user_id


def _manager(request: Request) -> CopilotSessionManager:
    return request.app.state.copilot_session_manager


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
