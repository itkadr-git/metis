"""Authenticated dashboard transport registered only for a configured Gemini pilot."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import Field, field_validator

from app.core.audit.service import AuditActor, AuditService, AuditTarget
from app.core.auth.dashboard_access import DashboardPrincipal
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_write_access,
    set_dashboard_error_format,
    validate_dashboard_session,
)
from app.core.exceptions import DashboardBadRequestError, DashboardConflictError
from app.modules.account_providers.gemini_auth import GeminiOwnerError
from app.modules.account_providers.gemini_enrollment import GeminiEnrollmentError
from app.modules.account_providers.gemini_pilot import GeminiPilot, Operator
from app.modules.shared.schemas import DashboardModel

_PRIVATE = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}
_REF = r"^[A-Za-z0-9_-]{43}$"


class _Consent(DashboardModel, extra="forbid", validate_by_name=False):
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_consent(cls, value: object) -> object:
        if value is not True:
            raise ValueError("Explicit consent required")
        return value


class _Selection(_Consent):
    project_ref: str = Field(pattern=_REF, repr=False)
    model: str = Field(min_length=1, max_length=128)


class _Confirm(_Consent):
    ref: str = Field(pattern=_REF, repr=False)


class _Preview(DashboardModel):
    ref: str = Field(repr=False)
    label: str
    billing: Literal["free_tier", "paid_api"]
    model: str


class _Claim(DashboardModel, extra="forbid", validate_by_name=False):
    flow_id: str = Field(pattern=_REF, repr=False)


class _Choice(DashboardModel):
    ref: str = Field(repr=False)
    label: str
    billing: Literal["free_tier", "paid_api"]
    models: tuple[str, ...]


class _Choices(DashboardModel):
    projects: list[_Choice]


class _Start(DashboardModel):
    flow_id: str = Field(repr=False)
    authorization_url: str = Field(repr=False)
    expires_in_seconds: int = 600


def pilot_router(pilot: GeminiPilot) -> APIRouter:
    router = APIRouter(
        prefix="/api/provider-accounts/gemini/auth",
        tags=["dashboard"],
        dependencies=[
            Depends(validate_dashboard_session),
            Depends(set_dashboard_error_format),
            Depends(require_dashboard_write_access),
        ],
    )

    async def operator(
        request: Request, response: Response, principal: DashboardPrincipal = Depends(require_dashboard_admin_access)
    ) -> Operator:
        response.headers.update(_PRIVATE)
        return await pilot.operator(request, principal)

    @router.get("/projects")
    async def projects(actor: Operator = Depends(operator)) -> _Choices:
        return _Choices(
            projects=[
                _Choice(ref=ref, label=p.label, billing=p.billing, models=p.models)
                for ref, p in pilot.choices(actor).items()
            ]
        )

    @router.post("/start")
    async def start(payload: _Selection, actor: Operator = Depends(operator)) -> _Start:
        try:
            flow_id, url = await pilot.start(actor, payload.project_ref, payload.model)
        except GeminiOwnerError as exc:
            raise DashboardConflictError("Gemini sign-in unavailable.", code=str(exc)) from None
        return _Start(flow_id=flow_id, authorization_url=url)

    @router.get("/callback", include_in_schema=False)
    async def callback(request: Request, actor: Operator = Depends(operator)) -> PlainTextResponse:
        params = request.query_params
        keys = [name for name in ("code", "error") if name in params]
        if len(params.getlist("state")) != 1 or len(keys) != 1 or len(params.getlist(keys[0])) != 1:
            raise DashboardBadRequestError("Invalid Google reply.")
        code = params.get("code")
        if code is not None and (not code or len(code) > 8192):
            raise DashboardBadRequestError("Invalid Google reply.")
        pilot.receive(actor, params["state"], code)
        return PlainTextResponse(
            "Вернитесь в Metis, чтобы увидеть результат подключения. Эту вкладку можно закрыть.",
            headers={**_PRIVATE, "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"},
        )

    @router.post("/poll")
    async def poll(
        payload: _Claim,
        request: Request,
        actor: Operator = Depends(operator),
        principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    ) -> dict[str, str]:
        try:
            outcome = await pilot.poll(actor, payload.flow_id)
        except (GeminiOwnerError, GeminiEnrollmentError) as exc:
            raise DashboardConflictError("Gemini enrollment failed.", code=str(exc)) from None
        if outcome is None:
            return {"status": "pending"}
        enrollment, model = outcome
        AuditService.log_async(
            "gemini_provider_account_onboarded",
            actor_ip=request.client.host if request.client else None,
            actor=AuditActor.from_principal(principal),
            target=AuditTarget("provider_account", f"gemini:{enrollment.owner.account_key}"),
            details={"provider": "gemini", "created": enrollment.created},
        )
        return {"status": "success", "model": model}

    @router.post("/source/preview")
    async def preview(payload: _Claim, actor: Operator = Depends(operator)) -> _Preview:
        ref, choice, model = pilot.preview_source(actor, payload.flow_id)
        return _Preview(ref=ref, label=choice.label, billing=choice.billing, model=model)

    @router.post("/source/confirm")
    async def confirm(
        payload: _Confirm,
        request: Request,
        actor: Operator = Depends(operator),
        principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    ) -> dict[str, str]:
        try:
            source_id, model = await pilot.prepare_source(actor, payload.ref)
        except GeminiEnrollmentError as exc:
            raise DashboardConflictError("Gemini source preparation failed.", code=str(exc)) from None
        AuditService.log_async(
            "gemini_project_source_prepared",
            actor_ip=request.client.host if request.client else None,
            actor=AuditActor.from_principal(principal),
            target=AuditTarget("model_source", source_id),
            details={"provider": "gemini"},
        )
        return {"status": "prepared", "model": model}

    @router.post("/cancel")
    async def cancel(payload: _Claim, actor: Operator = Depends(operator)) -> dict[str, str]:
        pilot.cancel(actor, payload.flow_id)
        return {"status": "cancelled"}

    return router
