"""Authenticated dashboard transport registered only for a configured Gemini pilot."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request, Response, Security
from fastapi.responses import PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, Field, field_validator

from app.core.audit.service import AuditActor, AuditService, AuditTarget
from app.core.auth.dashboard_access import DashboardPrincipal, Permission
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_permission,
    require_dashboard_write_access,
    set_dashboard_error_format,
    set_openai_error_format,
    validate_dashboard_session,
)
from app.core.exceptions import DashboardBadRequestError, DashboardConflictError, ProxyAuthError, ProxyModelNotAllowed
from app.modules.account_providers.gemini_auth import GeminiOwnerError
from app.modules.account_providers.gemini_enrollment import GeminiEnrollmentError
from app.modules.account_providers.gemini_pilot import GeminiPilot, GeminiProject, Operator
from app.modules.account_providers.gemini_pilot_access import ACCESS_SECONDS, PREVIEW_SECONDS, CatalogTarget
from app.modules.proxy.schemas import ModelListItem, ModelListResponse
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


class _ReconnectTarget(DashboardModel, extra="forbid", validate_by_name=False):
    account_key: str = Field(pattern=r"^gemini-api-[a-f0-9]{32}$", repr=False)
    last_refresh: AwareDatetime

    @field_validator("last_refresh", mode="before")
    @classmethod
    def observed_timestamp(cls, value: object) -> object:
        if not isinstance(value, str) or not value.endswith("Z") or len(value) > 27:
            raise ValueError("Use the timestamp from the selected account.")
        return value


class _Refresh(_Consent):
    account_key: str = Field(pattern=r"^gemini-api-[a-f0-9]{32}$", repr=False)
    ref: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)


class _Checked(DashboardModel):
    status: Literal["checked"] = "checked"
    permitted_models: int = Field(ge=0, le=100)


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


_KEY_ID = r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$"


class _AccessRequest(DashboardModel, extra="forbid", validate_by_name=False):
    api_key_id: str = Field(pattern=_KEY_ID, repr=False)
    account_key: str = Field(pattern=r"^gemini-api-[a-f0-9]{32}$", repr=False)
    model: str = Field(min_length=8, max_length=135)


class _AccessPreview(_Preview):
    expires_in_seconds: int = PREVIEW_SECONDS


class _AccessGranted(DashboardModel):
    status: Literal["granted"] = "granted"
    model: str
    expires_in_seconds: int = ACCESS_SECONDS


class _Revoke(_Consent):
    api_key_id: str = Field(pattern=_KEY_ID, repr=False)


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

    def choices(options: dict[str, GeminiProject]) -> _Choices:
        return _Choices(
            projects=[_Choice(ref=k, label=p.label, billing=p.billing, models=p.models) for k, p in options.items()]
        )

    @router.get("/projects")
    async def projects(actor: Operator = Depends(operator)) -> _Choices:
        return choices(pilot.choices(actor))

    @router.post("/catalog/refresh")
    async def refresh_catalog(
        payload: _Refresh,
        request: Request,
        actor: Operator = Depends(operator),
        principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    ) -> _Checked:
        try:
            count = await pilot.refresh.check(actor, payload.account_key, payload.ref)
        except GeminiEnrollmentError as exc:
            raise DashboardConflictError("Review the current Gemini catalog.", code=str(exc)) from None
        AuditService.log_async(
            "gemini_catalog_refreshed",
            actor_ip=request.client.host if request.client else None,
            actor=AuditActor.from_principal(principal),
            target=AuditTarget("provider_account", f"gemini:{payload.account_key}"),
            details={"provider": "gemini", "permittedModels": count},
        )
        return _Checked(permitted_models=count)

    @router.post("/reconnect/projects")
    async def reconnect_projects(payload: _ReconnectTarget, actor: Operator = Depends(operator)) -> _Choices:
        return choices(await pilot.reconnect_choices(actor, payload.account_key, payload.last_refresh))

    async def begin(payload: _Selection, actor: Operator, *, reconnect: bool) -> _Start:
        try:
            flow_id, url = await pilot.start(actor, payload.project_ref, payload.model, reconnect=reconnect)
        except GeminiOwnerError as exc:
            raise DashboardConflictError("Gemini sign-in unavailable.", code=str(exc)) from None
        return _Start(flow_id=flow_id, authorization_url=url)

    @router.post("/start")
    async def start(payload: _Selection, actor: Operator = Depends(operator)) -> _Start:
        return await begin(payload, actor, reconnect=False)

    @router.post("/reconnect/start")
    async def reconnect_start(payload: _Selection, actor: Operator = Depends(operator)) -> _Start:
        return await begin(payload, actor, reconnect=True)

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
        return {"status": "success" if enrollment.created else "reconnected", "model": model}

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

    access = APIRouter(
        prefix="/access",
        dependencies=[
            Depends(require_dashboard_permission(Permission.API_KEYS_READ)),
            Depends(require_dashboard_permission(Permission.API_KEYS_ASSIGN)),
        ],
    )

    @access.post("/preview")
    async def preview_access(payload: _AccessRequest, actor: Operator = Depends(operator)) -> _AccessPreview:
        target = CatalogTarget(payload.api_key_id, payload.account_key, payload.model)
        ref, decision = await pilot.catalog.preview(actor, target)
        return _AccessPreview(
            ref=ref, label=decision.choice.label, billing=decision.choice.billing, model=decision.target.model
        )

    @access.post("/confirm")
    async def confirm_access(
        payload: _Confirm,
        request: Request,
        actor: Operator = Depends(operator),
        principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    ) -> _AccessGranted:
        decision = await pilot.catalog.confirm(actor, payload.ref)
        AuditService.log_async(
            "gemini_catalog_access_granted",
            actor_ip=request.client.host if request.client else None,
            actor=AuditActor.from_principal(principal),
            target=AuditTarget("api_key", decision.target.key_id),
            details={"provider": "gemini", "model": decision.target.model},
        )
        return _AccessGranted(model=decision.target.model)

    @access.post("/revoke")
    async def revoke_access(
        payload: _Revoke,
        request: Request,
        actor: Operator = Depends(operator),
        principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    ) -> dict[str, str]:
        if pilot.catalog.revoke(actor, payload.api_key_id):
            AuditService.log_async(
                "gemini_catalog_access_revoked",
                actor_ip=request.client.host if request.client else None,
                actor=AuditActor.from_principal(principal),
                target=AuditTarget("api_key", payload.api_key_id),
                details={"provider": "gemini"},
            )
        return {"status": "revoked"}

    router.include_router(access)

    @router.post("/cancel")
    async def cancel(payload: _Claim, actor: Operator = Depends(operator)) -> dict[str, str]:
        pilot.cancel(actor, payload.flow_id)
        return {"status": "cancelled"}

    return router


def pilot_catalog_router(pilot: GeminiPilot) -> APIRouter:
    router = APIRouter(prefix="/api/gemini-pilot/v1", dependencies=[Depends(set_openai_error_format)])

    @router.get("/models", response_model_exclude_none=True)
    @router.get("/models/", response_model_exclude_none=True, include_in_schema=False)
    async def models(
        request: Request,
        response: Response,
        credentials: HTTPAuthorizationCredentials | None = Security(HTTPBearer(auto_error=False)),
    ) -> ModelListResponse:
        if not pilot.is_origin(request):
            raise ProxyModelNotAllowed("Use the configured pilot origin.")
        if credentials is None or len(request.headers.getlist("authorization")) != 1:
            raise ProxyAuthError("A single bearer key is required.")
        key = await pilot.catalog.authenticate(credentials.credentials.strip())
        decision = await pilot.catalog.discover(key.id, credentials.credentials.strip())
        response.headers.update(_PRIVATE)
        response.headers["Vary"] = "Authorization"
        if decision is None:
            return ModelListResponse(data=[])
        item = ModelListItem(id=decision.target.model, created=decision.created, owned_by="metis")
        return ModelListResponse(data=[item])

    return router
