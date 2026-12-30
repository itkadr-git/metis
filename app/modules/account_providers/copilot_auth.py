"""User-bound GitHub device onboarding for Copilot accounts."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.service import AuditActor, AuditService, AuditTarget
from app.core.auth.dashboard_access import DashboardPrincipal, Permission
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_permission,
    require_dashboard_write_access,
    set_dashboard_error_format,
    validate_dashboard_session,
)
from app.core.clients.copilot_oauth import (
    CopilotDeviceCode,
    CopilotDevicePending,
    CopilotOAuthError,
    CopilotToken,
    fetch_copilot_user,
    list_copilot_organizations,
    next_copilot_poll_interval,
    poll_copilot_device_token,
    request_copilot_device_code,
)
from app.core.crypto import TokenEncryptor
from app.core.exceptions import (
    DashboardConflictError,
    DashboardNotFoundError,
    DashboardPermissionError,
    DashboardServiceUnavailableError,
    DashboardUpstreamError,
)
from app.core.utils.request_id import get_request_id
from app.db.models import DashboardSettings
from app.db.session import get_session
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.onboarding import ProviderAccountImport, ProviderAccountOnboardingService
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.schemas import DashboardModel
from app.modules.account_providers.states import ProviderAccountState
from app.modules.settings.repository import SettingsRepository

_FLOW_ID_PATTERN: Final[str] = r"^[A-Za-z0-9_-]{32}$"
_AUDIT_ACTION: Final[str] = "copilot_provider_account_onboarded"
_MAX_PENDING: Final[int] = 8
_MAX_STORED: Final[int] = 32
_MAX_TERMINAL: Final[int] = 16
_TERMINAL: Final[frozenset[str]] = frozenset({"success", "expired", "denied", "error"})

CopilotFlowStatus = Literal["pending", "success", "expired", "denied", "error"]


class CopilotConfigResponse(DashboardModel):
    configured: bool
    client_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    required_organization: str | None = Field(default=None, exclude_if=lambda value: value is None)


class CopilotConfigRequest(DashboardModel, extra="forbid", validate_by_name=False):
    client_id: str = Field(min_length=1, max_length=256)
    required_organization: str = Field(min_length=1, max_length=256)


class CopilotStartRequest(DashboardModel, extra="forbid"):
    pass


class CopilotStartResponse(DashboardModel):
    flow_id: str = Field(pattern=_FLOW_ID_PATTERN, repr=False)
    verification_url: str
    user_code: str
    interval_seconds: int
    expires_in_seconds: int


class CopilotPollRequest(DashboardModel, extra="forbid", validate_by_name=False):
    flow_id: str = Field(pattern=_FLOW_ID_PATTERN, repr=False)


class CopilotStatusResponse(DashboardModel):
    status: CopilotFlowStatus
    error_message: str | None = Field(default=None, exclude_if=lambda value: value is None)
    account_key: str | None = Field(default=None, exclude_if=lambda value: value is None)
    created: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    previous_state: ProviderAccountState | None = Field(default=None, exclude_if=lambda value: value is None)
    interval_seconds: int | None = Field(default=None, exclude_if=lambda value: value is None)
    expires_in_seconds: int | None = Field(default=None, exclude_if=lambda value: value is None)


@dataclass(slots=True)
class _Flow:
    flow_id: str
    user_id: str
    client_id: str
    required_organization: str
    user_code: str
    verification_url: str
    interval_seconds: int
    expires_at: float
    device_code: str = field(repr=False)
    poll_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    created_at: float = 0.0
    status: CopilotFlowStatus = "pending"
    slow_down_count: int = 0
    error_message: str | None = None
    account_key: str | None = None
    account_created: bool | None = None
    account_previous_state: ProviderAccountState | None = None
    audit_claimed: bool = False
    finished_at: float | None = None


class CopilotDeviceFlowStore:
    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = asyncio.Lock()
        self._flows: dict[str, _Flow] = {}

    @property
    def lock(self) -> asyncio.Lock:
        return self._lock

    def create_locked(
        self, device: CopilotDeviceCode, user_id: str, client_id: str, required_organization: str
    ) -> _Flow:
        now = self._clock()
        self._expire_and_prune_locked(now)
        if (
            sum(flow.status == "pending" for flow in self._flows.values()) >= _MAX_PENDING
            or len(self._flows) >= _MAX_STORED
        ):
            raise CopilotOAuthError("copilot_flow_limit_reached", "Too many pending Copilot onboarding flows")
        flow = _Flow(
            flow_id=secrets.token_urlsafe(24),
            user_id=user_id,
            client_id=client_id,
            required_organization=required_organization,
            user_code=device.user_code,
            verification_url=device.verification_url,
            interval_seconds=device.interval_seconds,
            expires_at=now + device.expires_in_seconds,
            device_code=device.device_code,
            created_at=now,
        )
        self._flows[flow.flow_id] = flow
        return flow

    def get_locked(self, flow_id: str, user_id: str) -> _Flow | None:
        self._expire_and_prune_locked(self._clock())
        flow = self._flows.get(flow_id)
        return flow if flow is not None and flow.user_id == user_id else None

    def finish_error_locked(self, flow: _Flow, status: CopilotFlowStatus, message: str) -> None:
        flow.status = status
        flow.error_message = message
        flow.device_code = ""
        flow.finished_at = self._clock()

    def finish_success_locked(
        self, flow: _Flow, account_key: str, created: bool, previous_state: ProviderAccountState | None
    ) -> None:
        flow.status = "success"
        flow.error_message = None
        flow.account_key = account_key
        flow.account_created = created
        flow.account_previous_state = previous_state
        flow.device_code = ""
        flow.finished_at = self._clock()

    def clear_locked(self) -> None:
        self._flows.clear()

    def seconds_remaining_locked(self, flow: _Flow) -> int:
        return max(0, int(flow.expires_at - self._clock()))

    def claim_audit_locked(self, flow: _Flow) -> bool:
        if flow.audit_claimed:
            return False
        flow.audit_claimed = True
        return True

    def _expire_and_prune_locked(self, now: float) -> None:
        for flow in self._flows.values():
            if flow.status == "pending" and flow.expires_at <= now:
                self.finish_error_locked(flow, "expired", "GitHub device code expired")
        terminal = sorted(
            (flow for flow in self._flows.values() if flow.status in _TERMINAL), key=lambda flow: flow.finished_at or 0
        )
        for flow in terminal[: max(0, len(terminal) - _MAX_TERMINAL)]:
            self._flows.pop(flow.flow_id, None)


@dataclass(frozen=True, slots=True)
class _TransportPending:
    message: str


@dataclass(frozen=True, slots=True)
class _ProviderFailure:
    status: CopilotFlowStatus
    message: str


class CopilotOwnershipConflictError(Exception):
    pass


class CopilotDeviceOnboardingService:
    def __init__(
        self,
        repository: ProviderAccountRepository,
        store: CopilotDeviceFlowStore,
        settings: DashboardSettings,
    ) -> None:
        self._repository = repository
        self._onboarding = ProviderAccountOnboardingService(repository)
        self._store = store
        self._settings = settings

    async def start(self, user_id: str) -> CopilotStartResponse:
        client_id = (self._settings.copilot_oauth_client_id or "").strip()
        organization = (self._settings.copilot_required_organization or "").strip()
        if not client_id or not organization:
            raise DashboardServiceUnavailableError(
                "Copilot OAuth client and required organization must be configured",
                code="copilot_not_configured",
            )
        device = await request_copilot_device_code(client_id)
        async with self._store.lock:
            flow = self._store.create_locked(device, user_id, client_id, organization)
        return CopilotStartResponse(
            flow_id=flow.flow_id,
            verification_url=flow.verification_url,
            user_code=flow.user_code,
            interval_seconds=flow.interval_seconds,
            expires_in_seconds=device.expires_in_seconds,
        )

    async def poll(self, flow_id: str, user_id: str) -> CopilotStatusResponse:
        async with self._store.lock:
            flow = self._store.get_locked(flow_id, user_id)
            if flow is None:
                raise DashboardNotFoundError("Unknown Copilot onboarding flow", code="copilot_flow_not_found")
        async with flow.poll_lock:
            async with self._store.lock:
                current = self._store.get_locked(flow_id, user_id)
                if current is None:
                    raise DashboardNotFoundError("Unknown Copilot onboarding flow", code="copilot_flow_not_found")
                if current is not flow or current.status in _TERMINAL:
                    return self._outcome(current)
            result = await self._poll_provider(flow)
            if isinstance(result, CopilotToken):
                return await self._complete(flow, result, user_id)
            async with self._store.lock:
                current = self._store.get_locked(flow_id, user_id)
                if current is None:
                    raise DashboardNotFoundError("Unknown Copilot onboarding flow", code="copilot_flow_not_found")
                if current is not flow or current.status in _TERMINAL:
                    return self._outcome(current)
                if isinstance(result, _TransportPending):
                    return CopilotStatusResponse(
                        status="pending",
                        error_message=result.message,
                        interval_seconds=next_copilot_poll_interval(flow.interval_seconds, flow.slow_down_count),
                        expires_in_seconds=self._store.seconds_remaining_locked(flow),
                    )
                if isinstance(result, CopilotDevicePending):
                    if result.slow_down:
                        flow.slow_down_count += 1
                    return CopilotStatusResponse(
                        status="pending",
                        interval_seconds=next_copilot_poll_interval(flow.interval_seconds, flow.slow_down_count),
                        expires_in_seconds=self._store.seconds_remaining_locked(flow),
                    )
                if isinstance(result, _ProviderFailure):
                    self._store.finish_error_locked(flow, result.status, result.message)
                    return self._outcome(flow)
                raise AssertionError("unknown Copilot provider outcome")

    async def cancel(self, flow_id: str, user_id: str) -> CopilotStatusResponse:
        async with self._store.lock:
            flow = self._store.get_locked(flow_id, user_id)
            if flow is None:
                raise DashboardNotFoundError("Unknown Copilot onboarding flow", code="copilot_flow_not_found")
        async with flow.poll_lock:
            async with self._store.lock:
                if flow.status == "pending":
                    self._store.finish_error_locked(flow, "denied", "Copilot onboarding was cancelled")
                return self._outcome(flow)

    async def claim_success_audit_facts(self, flow_id: str, user_id: str) -> CopilotStatusResponse | None:
        async with self._store.lock:
            flow = self._store.get_locked(flow_id, user_id)
            if flow is None or flow.status != "success" or not self._store.claim_audit_locked(flow):
                return None
            return self._outcome(flow)

    async def _poll_provider(
        self, flow: _Flow
    ) -> CopilotToken | CopilotDevicePending | _TransportPending | _ProviderFailure:
        try:
            return await poll_copilot_device_token(flow.client_id, flow.device_code)
        except CopilotOAuthError as exc:
            if exc.code == "transport_error":
                return _TransportPending(exc.message)
            if exc.code == "authorization_pending":
                return CopilotDevicePending()
            if exc.code == "slow_down":
                return CopilotDevicePending(slow_down=True)
            if exc.code == "expired_token":
                return _ProviderFailure("expired", exc.message)
            if exc.code == "access_denied":
                return _ProviderFailure("denied", exc.message)
            return _ProviderFailure("error", exc.message)

    async def _complete(self, flow: _Flow, tokens: CopilotToken, user_id: str) -> CopilotStatusResponse:
        try:
            user = await fetch_copilot_user(tokens.access_token)
            organizations = await list_copilot_organizations(tokens.access_token)
        except CopilotOAuthError as exc:
            async with self._store.lock:
                self._store.finish_error_locked(flow, "error", exc.message)
                return self._outcome(flow)
        if flow.required_organization not in organizations:
            async with self._store.lock:
                self._store.finish_error_locked(
                    flow, "error", "GitHub user does not belong to the required organization"
                )
                return self._outcome(flow)
        subject = str(user.id)
        account_key = "copilot-user-" + hashlib.sha256(f"metis:copilot:v1\0{subject}".encode()).hexdigest()[:32]
        existing = await self._repository.get(ProviderKey.GITHUB_COPILOT, account_key)
        if existing is not None and existing.owner_user_id != user_id:
            raise CopilotOwnershipConflictError()
        try:
            result = await self._onboarding.onboard_account(
                ProviderAccountImport(
                    provider_key=ProviderKey.GITHUB_COPILOT,
                    account_key=account_key,
                    access_token=tokens.access_token,
                    access_expires_at=tokens.expires_at,
                    email=user.email,
                    display_name=user.display_name,
                    identity_subject=subject,
                    provider_project_id=flow.required_organization,
                    owner_user_id=user_id,
                )
            )
        except Exception as exc:
            logger = logging.getLogger(__name__)
            logger.error(
                "Copilot onboarding persistence failed request_id=%s exception_type=%s",
                get_request_id(),
                type(exc).__name__,
            )
            async with self._store.lock:
                self._store.finish_error_locked(flow, "error", "Copilot onboarding could not be stored")
                return self._outcome(flow)
        async with self._store.lock:
            self._store.finish_success_locked(flow, account_key, result.created, result.previous_state)
            return self._outcome(flow)

    def _outcome(self, flow: _Flow) -> CopilotStatusResponse:
        if flow.status == "pending":
            return CopilotStatusResponse(
                status="pending",
                error_message=flow.error_message,
                interval_seconds=next_copilot_poll_interval(flow.interval_seconds, flow.slow_down_count),
                expires_in_seconds=self._store.seconds_remaining_locked(flow),
            )
        return CopilotStatusResponse(
            status=flow.status,
            error_message=flow.error_message,
            account_key=flow.account_key,
            created=flow.account_created,
            previous_state=flow.account_previous_state,
        )


router = APIRouter(
    prefix="/api/provider-accounts/copilot/auth",
    dependencies=[
        Depends(set_dashboard_error_format),
        Depends(validate_dashboard_session),
        Depends(require_dashboard_write_access),
    ],
)


def _user_id(principal: DashboardPrincipal) -> str:
    if principal.user_id is None:
        raise DashboardPermissionError(
            "Copilot onboarding requires a dashboard user", code="copilot_dashboard_user_required"
        )
    return principal.user_id


async def _service(request: Request, session: AsyncSession) -> CopilotDeviceOnboardingService:
    return CopilotDeviceOnboardingService(
        ProviderAccountRepository(session, TokenEncryptor()),
        request.app.state.copilot_flow_store,
        await SettingsRepository(session).get_or_create(),
    )


async def _poll_and_respond(
    flow_id: str,
    request: Request,
    principal: DashboardPrincipal,
    session: AsyncSession,
) -> CopilotStatusResponse:
    user_id = _user_id(principal)
    service = await _service(request, session)
    try:
        outcome = await service.poll(flow_id, user_id)
        facts = await service.claim_success_audit_facts(flow_id, user_id)
    except CopilotOwnershipConflictError:
        raise DashboardConflictError(
            "GitHub account is already linked to another dashboard user", code="copilot_account_owned"
        ) from None
    if facts is not None and facts.account_key is not None:
        AuditService.log_async(
            _AUDIT_ACTION,
            actor_ip=request.client.host if request.client else None,
            actor=AuditActor.from_principal(principal),
            target=AuditTarget("provider_account", f"{ProviderKey.GITHUB_COPILOT.value}:{facts.account_key}"),
            details={"created": facts.created, "previous_state": facts.previous_state},
        )
    return outcome


@router.get("/config", response_model=CopilotConfigResponse)
async def read_copilot_config(session: AsyncSession = Depends(get_session)) -> CopilotConfigResponse:
    settings = await SettingsRepository(session).get_or_create()
    return CopilotConfigResponse(
        configured=bool(settings.copilot_oauth_client_id and settings.copilot_required_organization),
        client_id=settings.copilot_oauth_client_id,
        required_organization=settings.copilot_required_organization,
    )


@router.put("/config", response_model=CopilotConfigResponse)
async def update_copilot_config(
    payload: CopilotConfigRequest,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_permission(Permission.SECURITY_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> CopilotConfigResponse:
    settings = await SettingsRepository(session).update_copilot_oauth_config(
        payload.client_id.strip(),
        payload.required_organization.strip(),
    )
    store = request.app.state.copilot_flow_store
    async with store.lock:
        store.clear_locked()
    AuditService.log_async(
        "copilot_oauth_configured",
        actor_ip=request.client.host if request.client else None,
        actor=AuditActor.from_principal(principal),
        target=AuditTarget("provider", ProviderKey.GITHUB_COPILOT.value),
        details={"configured": True},
    )
    return CopilotConfigResponse(
        configured=True,
        client_id=settings.copilot_oauth_client_id,
        required_organization=settings.copilot_required_organization,
    )


@router.post("/start", response_model=CopilotStartResponse)
async def start_copilot_flow(
    request: Request,
    payload: CopilotStartRequest | None = None,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    session: AsyncSession = Depends(get_session),
) -> CopilotStartResponse:
    del payload
    try:
        service = await _service(request, session)
        return await service.start(_user_id(principal))
    except CopilotOAuthError as exc:
        if exc.code == "copilot_flow_limit_reached":
            raise DashboardConflictError(exc.message, code=exc.code) from None
        raise DashboardUpstreamError(exc.message, code=exc.code) from None


@router.post("/poll", response_model=CopilotStatusResponse)
async def poll_copilot_flow(
    payload: CopilotPollRequest,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    session: AsyncSession = Depends(get_session),
) -> CopilotStatusResponse:
    return await _poll_and_respond(payload.flow_id, request, principal, session)


@router.get("/status", response_model=CopilotStatusResponse)
async def copilot_flow_status(
    request: Request,
    flow_id: str = Query(alias="flowId", pattern=_FLOW_ID_PATTERN),
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    session: AsyncSession = Depends(get_session),
) -> CopilotStatusResponse:
    return await _poll_and_respond(flow_id, request, principal, session)


@router.post("/cancel", response_model=CopilotStatusResponse)
async def cancel_copilot_flow(
    payload: CopilotPollRequest,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    session: AsyncSession = Depends(get_session),
) -> CopilotStatusResponse:
    service = await _service(request, session)
    return await service.cancel(payload.flow_id, _user_id(principal))
