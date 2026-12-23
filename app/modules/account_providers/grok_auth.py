"""Dashboard device-onboarding of Grok (xAI) accounts over the RFC 8628 device flow.

Wires the isolated xAI OAuth client (`app.core.clients.xai_oauth`) and the
existing `ProviderAccountOnboardingService` into an operator-facing dashboard
increment: a start endpoint that opens a device authorization, and poll/status
endpoints that run ONE bounded provider token poll per call. While the flow is
pending the answers carry only the verification URL facts plus a poll-interval
hint; on success the tokens are persisted once through the existing encrypted
onboarding path. A separate catalog outcome accompanies the account's
identity and lifecycle state.

Credential discipline (mirrors the xAI client and the provider-account API):

- the device code never leaves this module's memory: no response field, no
  log line and no audit detail carries it, and it is dropped from the flow
  record as soon as the flow turns terminal;
- credentials are encrypted by the repository. Discovery uses only the
  stored account's access token; the response carries safe setup facts;
- provider failures surface through the client's fixed credential-safe
  messages (server `error_description` text, URLs and transport details are
  never echoed), and an unexpected failure collapses to one fixed internal
  message logged with the exception class name only.

Flow state is process-local and deliberately in-memory, separate from the
OpenAI OAuth flow state: it touches no database table, so a restart loses
pending flows and the operator simply starts a new one. The store is bounded
by count and by expiry -- expired pending flows turn terminal lazily, and
terminal flows are retained only up to a small cap so flow records cannot
accumulate.

After persistence, account-scoped catalog discovery runs outside the shared
flow lock. A separate admin action retries discovery without exchanging the
same grant or modifying client permissions.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.service import AuditActor, AuditService, AuditTarget
from app.core.auth.dashboard_access import DashboardPrincipal
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_write_access,
    set_dashboard_error_format,
    validate_dashboard_session,
)
from app.core.clients.xai_oauth import (
    XAI_OAUTH_ERROR_MESSAGES,
    XAI_TRANSPORT_ERROR_CODE,
    XaiDeviceCode,
    XaiDevicePending,
    XaiOAuthError,
    XaiTokens,
    extract_xai_account_claims,
    next_poll_interval,
    poll_xai_device_token,
    request_xai_device_code,
)
from app.core.crypto import TokenEncryptor
from app.core.exceptions import (
    DashboardConflictError,
    DashboardNotFoundError,
    DashboardServiceUnavailableError,
    DashboardUpstreamError,
)
from app.core.utils.request_id import get_request_id
from app.db.models import ProviderAccount
from app.db.session import get_session
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.errors import AccountProviderError
from app.modules.account_providers.onboarding import (
    ProviderAccountImport,
    ProviderAccountOnboardingService,
)
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.schemas import (
    GrokCatalogApplyRequest,
    GrokCatalogPreview,
    GrokCatalogPreviewRequest,
    GrokCatalogSyncRequest,
    GrokDevicePollRequest,
    GrokDeviceStartResponse,
    GrokDeviceStatusResponse,
    GrokSourceSetup,
    ProviderAccountView,
)
from app.modules.account_providers.states import ProviderAccountState
from app.modules.model_sources.grok_onboarding import (
    GrokApplyFailed,
    GrokDiscoveryFailed,
    GrokPreviewChanged,
    apply_grok_subscription_source,
    ensure_grok_subscription_source,
    preview_grok_subscription_source,
)

logger = logging.getLogger(__name__)

GrokDeviceFlowStatus = Literal["pending", "success", "expired", "denied", "error"]
_TERMINAL_FLOW_STATUSES: Final[frozenset[str]] = frozenset({"success", "expired", "denied", "error"})

# Provider identity this surface onboards for; the device flow always talks to
# xAI, so the provider key is fixed and never taken from a request.
_GROK_PROVIDER_KEY: Final[str] = ProviderKey.GROK.value
_AUDIT_ACTION: Final[str] = "grok_provider_account_onboarded"

# Bounds for the process-local flow store. Pending flows are capped tightly --
# each holds a live device code -- and terminal flows are kept only for status
# re-reads, oldest first out.
_MAX_PENDING_FLOWS: Final[int] = 8
_MAX_STORED_FLOWS: Final[int] = 32
_MAX_RETAINED_TERMINAL_FLOWS: Final[int] = 16

# Fixed credential-safe messages for outcomes the xAI client does not raise as
# an error: response-shape problems observed after a successful token poll,
# the lazy local expiry, and the collapse of unexpected internal failures.
_MISSING_IDENTITY_MESSAGE: Final[str] = "xAI authorization did not include an account identity"
_MISSING_REFRESH_MESSAGE: Final[str] = "xAI authorization did not include a refresh token"
_INTERNAL_ERROR_MESSAGE: Final[str] = "Grok device onboarding failed; start a new flow"
_EXPIRED_MESSAGE: Final[str] = XAI_OAUTH_ERROR_MESSAGES["expired_token"]

_UNKNOWN_FLOW_MESSAGE: Final[str] = "Unknown Grok device onboarding flow"
_CAPACITY_MESSAGE: Final[str] = "Too many pending Grok device onboarding flows; retry after one finishes"


class GrokDeviceFlowError(Exception):
    """Base class for flow-store errors; messages are fixed and credential-safe."""


class GrokDeviceFlowUnknownError(GrokDeviceFlowError):
    """Raised for a flow id this process never issued or lost to a restart."""

    def __init__(self) -> None:
        super().__init__(_UNKNOWN_FLOW_MESSAGE)


class GrokDeviceFlowCapacityError(GrokDeviceFlowError):
    """Raised when starting a flow would exceed the bounded store's pending cap."""

    def __init__(self) -> None:
        super().__init__(_CAPACITY_MESSAGE)


@dataclass(slots=True)
class _GrokDeviceFlow:
    """One device-onboarding flow's process-local state.

    `device_code` is the only secret here: it is excluded from the `repr`, it
    is cleared when the flow turns terminal, and it never leaves the store.
    """

    flow_id: str
    user_code: str
    verification_url: str
    interval_seconds: int
    expires_at: float
    device_code: str = field(repr=False)
    poll_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    created_at: float = 0.0
    status: GrokDeviceFlowStatus = "pending"
    slow_down_count: int = 0
    error_message: str | None = None
    account_key: str | None = None
    account_created: bool | None = None
    account_previous_state: ProviderAccountState | None = None
    source_setup: GrokSourceSetup | None = None
    audit_claimed: bool = False
    finished_at: float | None = None


class GrokDeviceFlowStore:
    """Process-local, in-memory registry of Grok device-onboarding flows.

    Deliberately in-memory and separate from the OpenAI OAuth flow state:
    nothing here touches the database, so a restart loses pending flows and an
    unknown flow id answers `grok_flow_not_found` (restart-loss is the
    documented recovery). Pending flows expire lazily to the `expired`
    terminal on the next look, and terminal flows are pruned oldest-first past
    the retention cap, so the store stays bounded by count and expiry.

    Methods suffixed `_locked` MUST be called with `lock` held.
    """

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._lock = asyncio.Lock()
        self._flows: dict[str, _GrokDeviceFlow] = {}
        self._clock = clock

    @property
    def lock(self) -> asyncio.Lock:
        return self._lock

    async def reset(self) -> None:
        """Drop every flow; used by tests to simulate a fresh process."""

        async with self._lock:
            self._flows.clear()

    def create_locked(self, device: XaiDeviceCode) -> _GrokDeviceFlow:
        """Register a new pending flow, refusing when the bounded store is full."""

        now = self._clock()
        self._expire_and_prune_locked(now)
        pending_count = sum(1 for flow in self._flows.values() if flow.status == "pending")
        if pending_count >= _MAX_PENDING_FLOWS or len(self._flows) >= _MAX_STORED_FLOWS:
            raise GrokDeviceFlowCapacityError()
        flow = _GrokDeviceFlow(
            flow_id=secrets.token_urlsafe(12),
            user_code=device.user_code,
            verification_url=device.verification_url,
            interval_seconds=device.interval_seconds,
            expires_at=now + device.expires_in_seconds,
            device_code=device.device_code,
            created_at=now,
        )
        self._flows[flow.flow_id] = flow
        return flow

    def get_locked(self, flow_id: str) -> _GrokDeviceFlow | None:
        """Resolve one flow by id, lazily expiring a pending flow past its deadline."""

        self._expire_and_prune_locked(self._clock())
        return self._flows.get(flow_id)

    def note_slow_down_locked(self, flow: _GrokDeviceFlow) -> int:
        """Record one RFC 8628 `slow_down` and return the widened next interval."""

        flow.slow_down_count += 1
        return next_poll_interval(flow.interval_seconds, flow.slow_down_count)

    def finish_error_locked(self, flow: _GrokDeviceFlow, *, status: GrokDeviceFlowStatus, message: str) -> None:
        """Turn a flow terminal with a fixed safe message, dropping its device code."""

        flow.status = status
        flow.error_message = message
        flow.finished_at = self._clock()
        flow.device_code = ""

    def finish_success_locked(
        self,
        flow: _GrokDeviceFlow,
        *,
        account_key: str,
        created: bool,
        previous_state: ProviderAccountState | None,
    ) -> None:
        """Record the onboarding outcome, dropping the flow's device code."""

        flow.status = "success"
        flow.error_message = None
        flow.account_key = account_key
        flow.account_created = created
        flow.account_previous_state = previous_state
        flow.finished_at = self._clock()
        flow.device_code = ""

    def claim_success_audit_locked(self, flow: _GrokDeviceFlow) -> bool:
        """Report -- exactly once per flow -- that its success still needs an audit event."""

        if flow.audit_claimed:
            return False
        flow.audit_claimed = True
        return True

    def seconds_remaining_locked(self, flow: _GrokDeviceFlow) -> int:
        return max(0, int(flow.expires_at - self._clock()))

    def _expire_and_prune_locked(self, now: float) -> None:
        for flow in self._flows.values():
            if flow.status == "pending" and flow.expires_at <= now:
                self.finish_error_locked(flow, status="expired", message=_EXPIRED_MESSAGE)
        terminal = sorted(
            (flow for flow in self._flows.values() if flow.status in _TERMINAL_FLOW_STATUSES),
            key=lambda flow: flow.finished_at or 0.0,
        )
        excess = len(terminal) - _MAX_RETAINED_TERMINAL_FLOWS
        for flow in terminal[: max(excess, 0)]:
            self._flows.pop(flow.flow_id, None)


_GROK_DEVICE_FLOW_STORE = GrokDeviceFlowStore()


@dataclass(frozen=True, slots=True)
class GrokDeviceFlowStart:
    """Renderable facts of a freshly started device flow (never the device code)."""

    flow_id: str
    user_code: str
    verification_url: str
    interval_seconds: int
    expires_in_seconds: int


@dataclass(frozen=True, slots=True)
class GrokDeviceFlowOutcome:
    """One poll's answer in domain terms.

    Pending carries the poll-interval hint and remaining lifetime; a terminal
    status carries its fixed safe message and, for success, the onboarded
    account's identity, lifecycle facts and catalog setup. No field carries
    credentials, device codes or raw provider errors.
    """

    status: GrokDeviceFlowStatus
    flow_id: str
    error_message: str | None = None
    interval_seconds: int | None = None
    expires_in_seconds: int | None = None
    account_key: str | None = None
    account_created: bool | None = None
    account_previous_state: ProviderAccountState | None = None
    source_setup: GrokSourceSetup | None = None


@dataclass(frozen=True, slots=True)
class _ProviderFailure:
    """A terminal provider failure from one poll: terminal status + fixed message."""

    status: GrokDeviceFlowStatus
    message: str


@dataclass(frozen=True, slots=True)
class _TransportPending:
    """A retryable transport failure: the flow stays pending with a fixed hint."""

    message: str


class GrokDeviceOnboardingService:
    """Device-flow onboarding of Grok accounts into the provider account store.

    One bounded provider poll per `poll_flow` call: the dashboard drives the
    RFC 8628 loop, so `authorization_pending` and `slow_down` return to the
    caller instead of a server-side sleep loop, and `slow_down` widens the
    reported interval. Success persists the tokens once through the existing
    encrypted onboarding service, keyed by the stable provider subject, so
    duplicate subjects hit the existing duplicate-identity refusal instead of
    a second record.
    """

    def __init__(
        self,
        onboarding: ProviderAccountOnboardingService,
        repository: ProviderAccountRepository,
        session: AsyncSession,
        *,
        store: GrokDeviceFlowStore = _GROK_DEVICE_FLOW_STORE,
    ) -> None:
        self._onboarding = onboarding
        self._repository = repository
        self._session = session
        self._store = store

    async def start_flow(self) -> GrokDeviceFlowStart:
        """Open one xAI device authorization and register its bounded flow state."""

        device = await request_xai_device_code(allow_direct_egress=True)
        async with self._store.lock:
            flow = self._store.create_locked(device)
        return GrokDeviceFlowStart(
            flow_id=flow.flow_id,
            user_code=flow.user_code,
            verification_url=flow.verification_url,
            interval_seconds=flow.interval_seconds,
            expires_in_seconds=device.expires_in_seconds,
        )

    async def poll_flow(self, flow_id: str) -> GrokDeviceFlowOutcome:
        """Run one bounded token poll for the flow and report its outcome.

        A per-flow lock serializes concurrent callers without blocking unrelated
        flows. Once a caller completes, the others re-read and return its stored
        terminal outcome instead of spending the same single-use grant again.
        """

        async with self._store.lock:
            flow = self._store.get_locked(flow_id)
            if flow is None:
                raise GrokDeviceFlowUnknownError()
        async with flow.poll_lock:
            async with self._store.lock:
                current = self._store.get_locked(flow_id)
                if current is None:
                    raise GrokDeviceFlowUnknownError()
                if current is not flow or current.status in _TERMINAL_FLOW_STATUSES:
                    return self._outcome(current)
            result = await self._poll_provider(flow)
            async with self._store.lock:
                current = self._store.get_locked(flow_id)
                if current is None:
                    raise GrokDeviceFlowUnknownError()
                if current is not flow or current.status in _TERMINAL_FLOW_STATUSES:
                    return self._outcome(current)
                if isinstance(result, _TransportPending):
                    return GrokDeviceFlowOutcome(
                        status="pending",
                        flow_id=flow.flow_id,
                        error_message=result.message,
                        interval_seconds=self._pending_interval(flow),
                        expires_in_seconds=self._store.seconds_remaining_locked(flow),
                    )
                if isinstance(result, XaiDevicePending):
                    interval = (
                        self._store.note_slow_down_locked(flow) if result.slow_down else self._pending_interval(flow)
                    )
                    return GrokDeviceFlowOutcome(
                        status="pending",
                        flow_id=flow.flow_id,
                        interval_seconds=interval,
                        expires_in_seconds=self._store.seconds_remaining_locked(flow),
                    )
                if isinstance(result, _ProviderFailure):
                    self._store.finish_error_locked(flow, status=result.status, message=result.message)
                    return self._outcome(flow)
                outcome = await self._complete_flow_locked(flow, result)
            if outcome.status != "success" or outcome.account_key is None:
                return outcome
            # Retain the completed login even if the caller disconnects during discovery.
            flow.source_setup = GrokSourceSetup(status="setup_failed")
            flow.source_setup = await self.sync_catalog(outcome.account_key) or GrokSourceSetup(status="superseded")
            return self._outcome(flow)

    async def preview_catalog(self, account_key: str, source_id: str | None) -> GrokCatalogPreview | None:
        return await preview_grok_subscription_source(self._session, self._repository, account_key, source_id)

    async def apply_catalog(self, payload: GrokCatalogApplyRequest) -> GrokSourceSetup | None:
        return await apply_grok_subscription_source(self._session, self._repository, payload)

    async def sync_catalog(self, account_key: str) -> GrokSourceSetup | None:
        return await ensure_grok_subscription_source(self._session, self._repository, account_key)

    async def claim_success_audit_facts(self, flow_id: str) -> GrokDeviceFlowOutcome | None:
        """Return the stored success facts once, for the caller's audit event."""

        async with self._store.lock:
            flow = self._store.get_locked(flow_id)
            if flow is None or flow.status != "success" or not self._store.claim_success_audit_locked(flow):
                return None
            return self._outcome(flow)

    async def _poll_provider(
        self, flow: _GrokDeviceFlow
    ) -> XaiTokens | XaiDevicePending | _TransportPending | _ProviderFailure:
        """One bounded token-endpoint exchange, mapped onto typed flow outcomes."""

        try:
            return await poll_xai_device_token(device_code=flow.device_code, allow_direct_egress=True)
        except XaiOAuthError as exc:
            if exc.code == XAI_TRANSPORT_ERROR_CODE:
                # The device code is still valid; keep the flow pending so the
                # operator can retry after the egress problem clears.
                return _TransportPending(exc.message)
            if exc.code == "expired_token":
                return _ProviderFailure(status="expired", message=exc.message)
            if exc.code == "access_denied":
                return _ProviderFailure(status="denied", message=exc.message)
            return _ProviderFailure(status="error", message=exc.message)

    async def _complete_flow_locked(self, flow: _GrokDeviceFlow, tokens: XaiTokens) -> GrokDeviceFlowOutcome:
        """Persist one successful poll through the encrypted onboarding path.

        Called with the store lock held, which serializes concurrent polls of
        the same flow so the single-use tokens are onboarded exactly once.
        """

        access_claims = extract_xai_account_claims(tokens.access_token)
        claims = extract_xai_account_claims(tokens.id_token or "")
        if not claims.subject:
            claims = access_claims
        subject = claims.subject
        if not subject:
            self._store.finish_error_locked(flow, status="error", message=_MISSING_IDENTITY_MESSAGE)
            return self._outcome(flow)
        if not tokens.refresh_token or not tokens.refresh_token.strip():
            self._store.finish_error_locked(flow, status="error", message=_MISSING_REFRESH_MESSAGE)
            return self._outcome(flow)
        try:
            onboarded = await self._onboarding.onboard_account(
                ProviderAccountImport(
                    provider_key=_GROK_PROVIDER_KEY,
                    account_key=subject,
                    access_token=tokens.access_token,
                    access_expires_at=tokens.expires_at or access_claims.expires_at,
                    refresh_token=tokens.refresh_token,
                    id_token=tokens.id_token,
                    email=claims.email,
                    display_name=claims.name,
                    identity_subject=subject,
                )
            )
        except AccountProviderError as exc:
            # Safe by contract: onboarding errors carry only provider keys,
            # account keys and state names, never credential values.
            self._store.finish_error_locked(flow, status="error", message=str(exc))
            return self._outcome(flow)
        except Exception as exc:
            logger.error(
                "Grok device onboarding failed request_id=%s exception_type=%s",
                get_request_id(),
                type(exc).__name__,
            )
            self._store.finish_error_locked(flow, status="error", message=_INTERNAL_ERROR_MESSAGE)
            return self._outcome(flow)
        self._store.finish_success_locked(
            flow,
            account_key=subject,
            created=onboarded.created,
            previous_state=onboarded.previous_state,
        )
        return self._outcome(flow)

    def _outcome(self, flow: _GrokDeviceFlow) -> GrokDeviceFlowOutcome:
        if flow.status == "pending":
            return GrokDeviceFlowOutcome(
                status="pending",
                flow_id=flow.flow_id,
                interval_seconds=self._pending_interval(flow),
                expires_in_seconds=self._store.seconds_remaining_locked(flow),
            )
        return GrokDeviceFlowOutcome(
            status=flow.status,
            flow_id=flow.flow_id,
            error_message=flow.error_message,
            account_key=flow.account_key,
            account_created=flow.account_created,
            account_previous_state=flow.account_previous_state,
            source_setup=flow.source_setup,
        )

    def _pending_interval(self, flow: _GrokDeviceFlow) -> int:
        return next_poll_interval(flow.interval_seconds, flow.slow_down_count)


router = APIRouter(
    prefix="/api/provider-accounts/grok/auth",
    tags=["dashboard"],
    dependencies=[Depends(validate_dashboard_session), Depends(set_dashboard_error_format)],
)

_FLOW_ID_MAX_LENGTH: Final[int] = 128


class GrokDeviceAuthContext:
    """Request-scoped encrypted onboarding path over the bounded flow store."""

    __slots__ = ("repository", "service")

    def __init__(self, session: AsyncSession) -> None:
        self.repository = ProviderAccountRepository(session, TokenEncryptor())
        self.service = GrokDeviceOnboardingService(
            ProviderAccountOnboardingService(self.repository),
            self.repository,
            session,
        )


def get_grok_device_auth_context(session: AsyncSession = Depends(get_session)) -> GrokDeviceAuthContext:
    return GrokDeviceAuthContext(session)


def _account_view(repository: ProviderAccountRepository, row: ProviderAccount) -> ProviderAccountView:
    # to_snapshot re-resolves the provider through the registry and maps the
    # stored state onto the declared enum, so a row corrupted outside the
    # repository fails closed instead of leaking an undeclared value.
    snapshot = repository.to_snapshot(row)
    return ProviderAccountView(
        provider=snapshot.provider.key.value,
        account_key=snapshot.account_key,
        state=snapshot.state,
        email=row.email,
        display_name=row.display_name,
        identity_subject=row.identity_subject,
        last_refresh=row.last_refresh,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _poll_and_respond(
    flow_id: str,
    request: Request,
    principal: DashboardPrincipal,
    context: GrokDeviceAuthContext,
) -> GrokDeviceStatusResponse:
    try:
        outcome = await context.service.poll_flow(flow_id)
    except GrokDeviceFlowUnknownError as exc:
        raise DashboardNotFoundError(str(exc), code="grok_flow_not_found") from None
    account: ProviderAccountView | None = None
    if outcome.status == "success" and outcome.account_key is not None:
        row = await context.repository.get(_GROK_PROVIDER_KEY, outcome.account_key)
        if row is not None:
            account = _account_view(context.repository, row)
    audited = await context.service.claim_success_audit_facts(flow_id)
    if audited is not None and audited.account_key is not None:
        # Identity and lifecycle facts only: no token, device code, user code
        # or verification URL ever enters the audit details.
        AuditService.log_async(
            _AUDIT_ACTION,
            actor_ip=request.client.host if request.client else None,
            actor=AuditActor.from_principal(principal),
            target=AuditTarget("provider_account", f"{_GROK_PROVIDER_KEY}:{audited.account_key}"),
            details={
                "provider": _GROK_PROVIDER_KEY,
                "account_key": audited.account_key,
                "created": bool(audited.account_created),
                "previous_state": (
                    None if audited.account_previous_state is None else audited.account_previous_state.value
                ),
            },
        )
    return GrokDeviceStatusResponse(
        status=outcome.status,
        error_message=outcome.error_message,
        interval_seconds=outcome.interval_seconds,
        expires_in_seconds=outcome.expires_in_seconds,
        account=account,
        created=outcome.account_created,
        previous_state=outcome.account_previous_state,
        source_setup=outcome.source_setup,
    )


@router.post("/sync/preview", response_model=GrokCatalogPreview)
async def preview_grok_catalog(
    payload: GrokCatalogPreviewRequest,
    response: Response,
    _admin_access: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: GrokDeviceAuthContext = Depends(get_grok_device_auth_context),
) -> GrokCatalogPreview:
    preview = await context.service.preview_catalog(payload.account_key, payload.source_id)
    if preview is None:
        raise DashboardNotFoundError("Unknown Grok account", code="provider_account_not_found")
    response.headers["Cache-Control"] = "no-store, private"
    return preview


@router.post("/sync/apply", response_model=GrokSourceSetup)
async def apply_grok_catalog(
    payload: GrokCatalogApplyRequest,
    request: Request,
    response: Response,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: GrokDeviceAuthContext = Depends(get_grok_device_auth_context),
) -> GrokSourceSetup:
    try:
        setup = await context.service.apply_catalog(payload)
    except GrokPreviewChanged:
        raise DashboardConflictError("Refresh the Grok preview before applying", code="grok_preview_changed") from None
    except GrokDiscoveryFailed as exc:
        raise DashboardUpstreamError("Could not confirm the Grok catalog", code=exc.status) from None
    except GrokApplyFailed:
        raise DashboardServiceUnavailableError("Could not apply the Grok preview", code="grok_apply_failed") from None
    if setup is None:
        raise DashboardNotFoundError("Unknown Grok account", code="provider_account_not_found")
    response.headers["Cache-Control"] = "no-store, private"
    AuditService.log_async(
        "grok_provider_catalog_applied",
        actor_ip=request.client.host if request.client else None,
        actor=AuditActor.from_principal(principal),
        target=AuditTarget("provider_account", f"{_GROK_PROVIDER_KEY}:{payload.account_key}"),
        details={"source_id": setup.source_id, "models": len(setup.models)},
    )
    return setup


@router.post("/sync", response_model=GrokSourceSetup)
async def sync_grok_catalog(
    payload: GrokCatalogSyncRequest,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: GrokDeviceAuthContext = Depends(get_grok_device_auth_context),
) -> GrokSourceSetup:
    setup = await context.service.sync_catalog(payload.account_key)
    if setup is None:
        raise DashboardNotFoundError("Unknown Grok account", code="provider_account_not_found")
    AuditService.log_async(
        "grok_provider_catalog_synced",
        actor_ip=request.client.host if request.client else None,
        actor=AuditActor.from_principal(principal),
        target=AuditTarget("provider_account", f"{_GROK_PROVIDER_KEY}:{payload.account_key}"),
        details={"status": setup.status, "models": len(setup.models)},
    )
    return setup


@router.post("/start", response_model=GrokDeviceStartResponse)
async def start_grok_device_flow(
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: GrokDeviceAuthContext = Depends(get_grok_device_auth_context),
) -> GrokDeviceStartResponse:
    try:
        started = await context.service.start_flow()
    except XaiOAuthError as exc:
        # Fixed credential-safe message and allowlisted code from the client.
        raise DashboardUpstreamError(exc.message, code=exc.code) from None
    except GrokDeviceFlowCapacityError as exc:
        raise DashboardConflictError(str(exc), code="grok_flow_limit_reached") from None
    return GrokDeviceStartResponse(
        flow_id=started.flow_id,
        verification_url=started.verification_url,
        user_code=started.user_code,
        interval_seconds=started.interval_seconds,
        expires_in_seconds=started.expires_in_seconds,
    )


@router.post("/poll", response_model=GrokDeviceStatusResponse)
async def poll_grok_device_flow(
    payload: GrokDevicePollRequest,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: GrokDeviceAuthContext = Depends(get_grok_device_auth_context),
) -> GrokDeviceStatusResponse:
    return await _poll_and_respond(payload.flow_id, request, principal, context)


@router.get("/status", response_model=GrokDeviceStatusResponse)
async def grok_device_flow_status(
    request: Request,
    flow_id: str = Query(alias="flowId", min_length=1, max_length=_FLOW_ID_MAX_LENGTH),
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: GrokDeviceAuthContext = Depends(get_grok_device_auth_context),
) -> GrokDeviceStatusResponse:
    return await _poll_and_respond(flow_id, request, principal, context)
