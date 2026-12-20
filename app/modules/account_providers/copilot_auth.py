"""Dashboard device-onboarding of GitHub Copilot accounts over the GitHub device flow.

Wires the isolated GitHub Copilot auth client (`app.core.clients.copilot_oauth`)
and the existing `ProviderAccountOnboardingService` into an operator-facing
dashboard increment: a start endpoint that opens one GitHub device
authorization under a stable operator-supplied account key, and poll/status
endpoints that run ONE bounded GitHub token poll per call. While the flow is
pending the answers carry only the verification URL facts plus a poll-interval
hint; once the flow mints the durable GitHub user token it first proves access
by exchanging the Copilot session token exactly once, and only then persists
the durable GitHub token as the access credential through the existing
encrypted onboarding path.

Credential discipline (mirrors the Copilot client and the provider-account API):

- the device code never leaves this module's memory: no response field, no log
  line and no audit detail carries it, and it is dropped from the flow record
  as soon as the flow turns terminal;
- the durable GitHub token exists only as an in-flight client result and an
  onboarding request argument that the repository encrypts; every response
  renders identity, metadata and lifecycle state only;
- the short-lived Copilot session token is proof of access only: it is never
  persisted, never returned and never logged, and only its expiry instant and
  refresh hint survive the exchange as safe metadata;
- provider failures surface through the client's fixed credential-safe
  messages (server `error_description` text, GitHub API `message` text, URLs
  and transport details are never echoed), and an unexpected failure collapses
  to one fixed internal message logged with the exception class name only.

Identity discipline: the account key is exactly the stable opaque identifier
the operator supplied at start -- it is never derived from the device code,
the durable GitHub token or the session metadata -- and no identity subject is
invented: the device flow yields no verifiable upstream subject, so
`identity_subject` stays absent and the store's duplicate-subject machinery
stays out of the flow.

Flow state is process-local and deliberately in-memory, separate from both the
OpenAI OAuth flow state and the Grok device-flow store: it touches no database
table, so a restart loses pending flows and the operator simply starts a new
one. The store is bounded by count and by expiry -- expired pending flows turn
terminal lazily, and terminal flows are retained only up to a small cap so
flow records cannot accumulate.

The surface stays out of request routing, account selection, model sources and
any token-refresh scheduling: wiring Copilot accounts into request serving
needs a separate decision on the shared-pool/deployment conditions, so no
route here serves a model request. There is no frontend here; these endpoints
are the contract.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.service import AuditActor, AuditService, AuditTarget
from app.core.auth.dashboard_access import DashboardPrincipal
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_write_access,
    set_dashboard_error_format,
    validate_dashboard_session,
)
from app.core.clients.copilot_oauth import (
    COPILOT_OAUTH_ERROR_MESSAGES,
    COPILOT_TRANSPORT_ERROR_CODE,
    CopilotDeviceCode,
    CopilotDevicePending,
    CopilotOAuthError,
    GitHubTokens,
    exchange_copilot_session_token,
    next_poll_interval,
    poll_github_device_token,
    request_github_device_code,
)
from app.core.crypto import TokenEncryptor
from app.core.exceptions import (
    DashboardBadRequestError,
    DashboardConflictError,
    DashboardNotFoundError,
    DashboardUpstreamError,
)
from app.core.utils.request_id import get_request_id
from app.db.models import ProviderAccount
from app.db.session import get_session
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.errors import AccountProviderError, InvalidAccountIdentityError
from app.modules.account_providers.onboarding import (
    ProviderAccountImport,
    ProviderAccountOnboardingService,
)
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.schemas import (
    CopilotDevicePollRequest,
    CopilotDeviceStartRequest,
    CopilotDeviceStartResponse,
    CopilotDeviceStatusResponse,
    ProviderAccountView,
)
from app.modules.account_providers.states import ProviderAccountState

logger = logging.getLogger(__name__)

CopilotDeviceFlowStatus = Literal["pending", "success", "expired", "denied", "error"]
_TERMINAL_FLOW_STATUSES: Final[frozenset[str]] = frozenset({"success", "expired", "denied", "error"})

# Provider identity this surface onboards for; the device flow always talks to
# GitHub, so the provider key is fixed and never taken from a request.
_COPILOT_PROVIDER_KEY: Final[str] = ProviderKey.GITHUB_COPILOT.value
_AUDIT_ACTION: Final[str] = "copilot_provider_account_onboarded"

# Bounds for the process-local flow store. Pending flows are capped tightly --
# each holds a live device code -- and terminal flows are kept only for status
# re-reads, oldest first out.
_MAX_PENDING_FLOWS: Final[int] = 8
_MAX_STORED_FLOWS: Final[int] = 32
_MAX_RETAINED_TERMINAL_FLOWS: Final[int] = 16

# Fixed credential-safe messages for outcomes the Copilot client does not raise
# as an error: the collapse of unexpected internal failures and the lazy local
# expiry. Denial and expiry messages otherwise come from the client's
# allowlist, and the session exchange proof failure reuses its fixed message.
_INTERNAL_ERROR_MESSAGE: Final[str] = "Copilot device onboarding failed; start a new flow"
_EXPIRED_MESSAGE: Final[str] = COPILOT_OAUTH_ERROR_MESSAGES["expired_token"]

_UNKNOWN_FLOW_MESSAGE: Final[str] = "Unknown Copilot device onboarding flow"
_CAPACITY_MESSAGE: Final[str] = "Too many pending Copilot device onboarding flows; retry after one finishes"


class CopilotDeviceFlowError(Exception):
    """Base class for flow-store errors; messages are fixed and credential-safe."""


class CopilotDeviceFlowUnknownError(CopilotDeviceFlowError):
    """Raised for a flow id this process never issued or lost to a restart."""

    def __init__(self) -> None:
        super().__init__(_UNKNOWN_FLOW_MESSAGE)


class CopilotDeviceFlowCapacityError(CopilotDeviceFlowError):
    """Raised when starting a flow would exceed the bounded store's pending cap."""

    def __init__(self) -> None:
        super().__init__(_CAPACITY_MESSAGE)


@dataclass(slots=True)
class _CopilotDeviceFlow:
    """One device-onboarding flow's process-local state.

    `device_code` is the only secret here: it is excluded from the `repr`, it
    is cleared when the flow turns terminal, and it never leaves the store.
    The Copilot session token never enters the record at all; only its safe
    expiry/refresh metadata is kept after the proof exchange.
    """

    flow_id: str
    account_key: str
    user_code: str
    verification_url: str
    interval_seconds: int
    expires_at: float
    device_code: str = field(repr=False)
    poll_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    created_at: float = 0.0
    status: CopilotDeviceFlowStatus = "pending"
    slow_down_count: int = 0
    error_message: str | None = None
    account_created: bool | None = None
    account_previous_state: ProviderAccountState | None = None
    session_expires_at: datetime | None = None
    session_refresh_in_seconds: int | None = None
    audit_claimed: bool = False
    finished_at: float | None = None


class CopilotDeviceFlowStore:
    """Process-local, in-memory registry of Copilot device-onboarding flows.

    Deliberately in-memory and separate from both the OpenAI OAuth flow state
    and the Grok device-flow store: nothing here touches the database, so a
    restart loses pending flows and an unknown flow id answers
    `copilot_flow_not_found` (restart-loss is the documented recovery). Pending
    flows expire lazily to the `expired` terminal on the next look, and
    terminal flows are pruned oldest-first past the retention cap, so the store
    stays bounded by count and expiry.

    Methods suffixed `_locked` MUST be called with `lock` held.
    """

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._lock = asyncio.Lock()
        self._flows: dict[str, _CopilotDeviceFlow] = {}
        self._clock = clock

    @property
    def lock(self) -> asyncio.Lock:
        return self._lock

    async def reset(self) -> None:
        """Drop every flow; used by tests to simulate a fresh process."""

        async with self._lock:
            self._flows.clear()

    def create_locked(self, device: CopilotDeviceCode, *, account_key: str) -> _CopilotDeviceFlow:
        """Register a new pending flow, refusing when the bounded store is full."""

        now = self._clock()
        self._expire_and_prune_locked(now)
        pending_count = sum(1 for flow in self._flows.values() if flow.status == "pending")
        if pending_count >= _MAX_PENDING_FLOWS or len(self._flows) >= _MAX_STORED_FLOWS:
            raise CopilotDeviceFlowCapacityError()
        flow = _CopilotDeviceFlow(
            flow_id=secrets.token_urlsafe(12),
            account_key=account_key,
            user_code=device.user_code,
            verification_url=device.verification_url,
            interval_seconds=device.interval_seconds,
            expires_at=now + device.expires_in_seconds,
            device_code=device.device_code,
            created_at=now,
        )
        self._flows[flow.flow_id] = flow
        return flow

    def get_locked(self, flow_id: str) -> _CopilotDeviceFlow | None:
        """Resolve one flow by id, lazily expiring a pending flow past its deadline."""

        self._expire_and_prune_locked(self._clock())
        return self._flows.get(flow_id)

    def note_slow_down_locked(self, flow: _CopilotDeviceFlow) -> int:
        """Record one RFC 8628 `slow_down` and return the widened next interval."""

        flow.slow_down_count += 1
        return next_poll_interval(flow.interval_seconds, flow.slow_down_count)

    def finish_error_locked(self, flow: _CopilotDeviceFlow, *, status: CopilotDeviceFlowStatus, message: str) -> None:
        """Turn a flow terminal with a fixed safe message, dropping its device code."""

        flow.status = status
        flow.error_message = message
        flow.finished_at = self._clock()
        flow.device_code = ""

    def finish_success_locked(
        self,
        flow: _CopilotDeviceFlow,
        *,
        created: bool,
        previous_state: ProviderAccountState | None,
        session_expires_at: datetime,
        session_refresh_in_seconds: int | None,
    ) -> None:
        """Record the onboarding outcome and safe session metadata, dropping the device code.

        The Copilot session token itself was already discarded by the caller:
        only its expiry instant and refresh hint are recorded here.
        """

        flow.status = "success"
        flow.error_message = None
        flow.account_created = created
        flow.account_previous_state = previous_state
        flow.session_expires_at = session_expires_at
        flow.session_refresh_in_seconds = session_refresh_in_seconds
        flow.finished_at = self._clock()
        flow.device_code = ""

    def claim_success_audit_locked(self, flow: _CopilotDeviceFlow) -> bool:
        """Report -- exactly once per flow -- that its success still needs an audit event."""

        if flow.audit_claimed:
            return False
        flow.audit_claimed = True
        return True

    def seconds_remaining_locked(self, flow: _CopilotDeviceFlow) -> int:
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


_COPILOT_DEVICE_FLOW_STORE = CopilotDeviceFlowStore()


@dataclass(frozen=True, slots=True)
class CopilotDeviceFlowStart:
    """Renderable facts of a freshly started device flow (never the device code)."""

    flow_id: str
    user_code: str
    verification_url: str
    interval_seconds: int
    expires_in_seconds: int


@dataclass(frozen=True, slots=True)
class CopilotDeviceFlowOutcome:
    """One poll's answer in domain terms.

    Pending carries the poll-interval hint and remaining lifetime; a terminal
    status carries its fixed safe message and, for success, the onboarded
    account's identity and lifecycle facts plus the session's safe metadata
    (expiry instant and refresh hint -- never the session token). No field
    ever carries a token, a device code, a user code, or provider response
    text.
    """

    status: CopilotDeviceFlowStatus
    flow_id: str
    error_message: str | None = None
    interval_seconds: int | None = None
    expires_in_seconds: int | None = None
    account_key: str | None = None
    account_created: bool | None = None
    account_previous_state: ProviderAccountState | None = None
    session_expires_at: datetime | None = None
    session_refresh_in_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class _ProviderFailure:
    """A terminal provider failure from one poll: terminal status + fixed message."""

    status: CopilotDeviceFlowStatus
    message: str


@dataclass(frozen=True, slots=True)
class _TransportPending:
    """A retryable transport failure: the flow stays pending with a fixed hint."""

    message: str


class CopilotDeviceOnboardingService:
    """Device-flow onboarding of GitHub Copilot accounts into the provider account store.

    One bounded GitHub token poll per `poll_flow` call: the dashboard drives
    the RFC 8628 loop, so `authorization_pending` and `slow_down` return to
    the caller instead of a server-side sleep loop, and `slow_down` widens the
    reported interval. On a durable GitHub token the flow first exchanges the
    Copilot session token once as proof that the token works, then persists
    the durable token -- and no refresh credential, per the Copilot profile --
    under the operator-supplied account key, so an onboarded key updates its
    one record instead of forking a second.
    """

    def __init__(
        self,
        onboarding: ProviderAccountOnboardingService,
        repository: ProviderAccountRepository,
        *,
        store: CopilotDeviceFlowStore = _COPILOT_DEVICE_FLOW_STORE,
    ) -> None:
        self._onboarding = onboarding
        self._repository = repository
        self._store = store

    async def start_flow(self, *, account_key: str) -> CopilotDeviceFlowStart:
        """Open one GitHub device authorization and register its bounded flow state."""

        if not account_key.strip():
            raise InvalidAccountIdentityError(_COPILOT_PROVIDER_KEY)
        device = await request_github_device_code(allow_direct_egress=True)
        async with self._store.lock:
            flow = self._store.create_locked(device, account_key=account_key)
        return CopilotDeviceFlowStart(
            flow_id=flow.flow_id,
            user_code=flow.user_code,
            verification_url=flow.verification_url,
            interval_seconds=flow.interval_seconds,
            expires_in_seconds=device.expires_in_seconds,
        )

    async def poll_flow(self, flow_id: str) -> CopilotDeviceFlowOutcome:
        """Run one bounded token poll for the flow and report its outcome.

        A per-flow lock serializes concurrent callers without blocking unrelated
        flows. Once a caller completes, the others re-read and return its stored
        terminal outcome instead of spending the same single-use grant again.
        """

        async with self._store.lock:
            flow = self._store.get_locked(flow_id)
            if flow is None:
                raise CopilotDeviceFlowUnknownError()
            if flow.status in _TERMINAL_FLOW_STATUSES:
                return self._outcome(flow)
        async with flow.poll_lock:
            async with self._store.lock:
                current = self._store.get_locked(flow_id)
                if current is None:
                    raise CopilotDeviceFlowUnknownError()
                if current is not flow or current.status in _TERMINAL_FLOW_STATUSES:
                    return self._outcome(current)
            result = await self._poll_provider(flow)
            async with self._store.lock:
                current = self._store.get_locked(flow_id)
                if current is None:
                    raise CopilotDeviceFlowUnknownError()
                if current is not flow or current.status in _TERMINAL_FLOW_STATUSES:
                    return self._outcome(current)
                if isinstance(result, _TransportPending):
                    return CopilotDeviceFlowOutcome(
                        status="pending",
                        flow_id=flow.flow_id,
                        error_message=result.message,
                        interval_seconds=self._pending_interval(flow),
                        expires_in_seconds=self._store.seconds_remaining_locked(flow),
                    )
                if isinstance(result, CopilotDevicePending):
                    interval = (
                        self._store.note_slow_down_locked(flow) if result.slow_down else self._pending_interval(flow)
                    )
                    return CopilotDeviceFlowOutcome(
                        status="pending",
                        flow_id=flow.flow_id,
                        interval_seconds=interval,
                        expires_in_seconds=self._store.seconds_remaining_locked(flow),
                    )
                if isinstance(result, _ProviderFailure):
                    self._store.finish_error_locked(flow, status=result.status, message=result.message)
                    return self._outcome(flow)
                return await self._complete_flow_locked(flow, result)

    async def claim_success_audit_facts(self, flow_id: str) -> CopilotDeviceFlowOutcome | None:
        """Return the stored success facts once, for the caller's audit event."""

        async with self._store.lock:
            flow = self._store.get_locked(flow_id)
            if flow is None or flow.status != "success" or not self._store.claim_success_audit_locked(flow):
                return None
            return self._outcome(flow)

    async def _poll_provider(
        self, flow: _CopilotDeviceFlow
    ) -> GitHubTokens | CopilotDevicePending | _TransportPending | _ProviderFailure:
        """One bounded token-endpoint exchange, mapped onto typed flow outcomes."""

        try:
            return await poll_github_device_token(device_code=flow.device_code, allow_direct_egress=True)
        except CopilotOAuthError as exc:
            if exc.code == COPILOT_TRANSPORT_ERROR_CODE:
                # The device code is still valid; keep the flow pending so the
                # operator can retry after the egress problem clears.
                return _TransportPending(exc.message)
            if exc.code == "expired_token":
                return _ProviderFailure(status="expired", message=exc.message)
            if exc.code == "access_denied":
                return _ProviderFailure(status="denied", message=exc.message)
            return _ProviderFailure(status="error", message=exc.message)

    async def _complete_flow_locked(self, flow: _CopilotDeviceFlow, tokens: GitHubTokens) -> CopilotDeviceFlowOutcome:
        """Prove access, then persist one successful poll through the encrypted path.

        Called with the store lock held, which serializes concurrent polls of
        the same flow so the single-use tokens are onboarded exactly once. The
        Copilot session exchange runs first as proof that the durable GitHub
        token works: a failed proof turns the flow terminal `error` and leaves
        the store untouched. The session token itself is dropped when this
        method returns; only its safe expiry/refresh metadata reaches the flow
        record, and the durable GitHub token is stored as the access
        credential with no refresh token (the Copilot profile) and no invented
        identity subject.
        """

        try:
            session = await exchange_copilot_session_token(github_token=tokens.github_token, allow_direct_egress=True)
        except CopilotOAuthError as exc:
            self._store.finish_error_locked(flow, status="error", message=exc.message)
            return self._outcome(flow)
        except Exception as exc:
            logger.error(
                "Copilot session proof failed request_id=%s exception_type=%s",
                get_request_id(),
                type(exc).__name__,
            )
            self._store.finish_error_locked(flow, status="error", message=_INTERNAL_ERROR_MESSAGE)
            return self._outcome(flow)
        try:
            onboarded = await self._onboarding.onboard_account(
                ProviderAccountImport(
                    provider_key=_COPILOT_PROVIDER_KEY,
                    account_key=flow.account_key,
                    # The durable GitHub user token is the stored access
                    # credential; the Copilot descriptor declares the optional
                    # refresh profile, so the import legitimately carries no
                    # refresh token.
                    access_token=tokens.github_token,
                    refresh_token=None,
                    id_token=None,
                    # The device flow yields no verifiable upstream subject;
                    # the operator-supplied account key is the whole identity.
                    identity_subject=None,
                )
            )
        except AccountProviderError as exc:
            # Safe by contract: onboarding errors carry only provider keys,
            # account keys and state names, never credential values.
            self._store.finish_error_locked(flow, status="error", message=str(exc))
            return self._outcome(flow)
        except Exception as exc:
            logger.error(
                "Copilot device onboarding failed request_id=%s exception_type=%s",
                get_request_id(),
                type(exc).__name__,
            )
            self._store.finish_error_locked(flow, status="error", message=_INTERNAL_ERROR_MESSAGE)
            return self._outcome(flow)
        self._store.finish_success_locked(
            flow,
            created=onboarded.created,
            previous_state=onboarded.previous_state,
            session_expires_at=session.expires_at,
            session_refresh_in_seconds=session.refresh_in_seconds,
        )
        return self._outcome(flow)

    def _outcome(self, flow: _CopilotDeviceFlow) -> CopilotDeviceFlowOutcome:
        if flow.status == "pending":
            return CopilotDeviceFlowOutcome(
                status="pending",
                flow_id=flow.flow_id,
                interval_seconds=self._pending_interval(flow),
                expires_in_seconds=self._store.seconds_remaining_locked(flow),
            )
        return CopilotDeviceFlowOutcome(
            status=flow.status,
            flow_id=flow.flow_id,
            error_message=flow.error_message,
            account_key=flow.account_key,
            account_created=flow.account_created,
            account_previous_state=flow.account_previous_state,
            session_expires_at=flow.session_expires_at,
            session_refresh_in_seconds=flow.session_refresh_in_seconds,
        )

    def _pending_interval(self, flow: _CopilotDeviceFlow) -> int:
        return next_poll_interval(flow.interval_seconds, flow.slow_down_count)


router = APIRouter(
    prefix="/api/provider-accounts/copilot/auth",
    tags=["dashboard"],
    dependencies=[Depends(validate_dashboard_session), Depends(set_dashboard_error_format)],
)

_FLOW_ID_MAX_LENGTH: Final[int] = 128


class CopilotDeviceAuthContext:
    """Request-scoped encrypted onboarding path over the bounded flow store."""

    __slots__ = ("repository", "service")

    def __init__(self, session: AsyncSession) -> None:
        self.repository = ProviderAccountRepository(session, TokenEncryptor())
        self.service = CopilotDeviceOnboardingService(
            ProviderAccountOnboardingService(self.repository),
            self.repository,
        )


def get_copilot_device_auth_context(session: AsyncSession = Depends(get_session)) -> CopilotDeviceAuthContext:
    return CopilotDeviceAuthContext(session)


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
    context: CopilotDeviceAuthContext,
) -> CopilotDeviceStatusResponse:
    try:
        outcome = await context.service.poll_flow(flow_id)
    except CopilotDeviceFlowUnknownError as exc:
        raise DashboardNotFoundError(str(exc), code="copilot_flow_not_found") from None
    account: ProviderAccountView | None = None
    if outcome.status == "success" and outcome.account_key is not None:
        row = await context.repository.get(_COPILOT_PROVIDER_KEY, outcome.account_key)
        if row is not None:
            account = _account_view(context.repository, row)
    audited = await context.service.claim_success_audit_facts(flow_id)
    if audited is not None and audited.account_key is not None:
        # Identity and lifecycle facts only: no token, device code, user code,
        # session expiry or verification URL ever enters the audit details.
        AuditService.log_async(
            _AUDIT_ACTION,
            actor_ip=request.client.host if request.client else None,
            actor=AuditActor.from_principal(principal),
            target=AuditTarget("provider_account", f"{_COPILOT_PROVIDER_KEY}:{audited.account_key}"),
            details={
                "provider": _COPILOT_PROVIDER_KEY,
                "account_key": audited.account_key,
                "created": bool(audited.account_created),
                "previous_state": (
                    None if audited.account_previous_state is None else audited.account_previous_state.value
                ),
            },
        )
    return CopilotDeviceStatusResponse(
        status=outcome.status,
        error_message=outcome.error_message,
        interval_seconds=outcome.interval_seconds,
        expires_in_seconds=outcome.expires_in_seconds,
        account=account,
        created=outcome.account_created,
        previous_state=outcome.account_previous_state,
        session_expires_at=outcome.session_expires_at,
        session_refresh_in_seconds=outcome.session_refresh_in_seconds,
    )


@router.post("/start", response_model=CopilotDeviceStartResponse)
async def start_copilot_device_flow(
    payload: CopilotDeviceStartRequest,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: CopilotDeviceAuthContext = Depends(get_copilot_device_auth_context),
) -> CopilotDeviceStartResponse:
    try:
        started = await context.service.start_flow(account_key=payload.account_key)
    except CopilotOAuthError as exc:
        # Fixed credential-safe message and allowlisted code from the client.
        raise DashboardUpstreamError(exc.message, code=exc.code) from None
    except CopilotDeviceFlowCapacityError as exc:
        raise DashboardConflictError(str(exc), code="copilot_flow_limit_reached") from None
    except InvalidAccountIdentityError as exc:
        raise DashboardBadRequestError(str(exc), code="invalid_account_identity") from None
    return CopilotDeviceStartResponse(
        flow_id=started.flow_id,
        verification_url=started.verification_url,
        user_code=started.user_code,
        interval_seconds=started.interval_seconds,
        expires_in_seconds=started.expires_in_seconds,
    )


@router.post("/poll", response_model=CopilotDeviceStatusResponse)
async def poll_copilot_device_flow(
    payload: CopilotDevicePollRequest,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: CopilotDeviceAuthContext = Depends(get_copilot_device_auth_context),
) -> CopilotDeviceStatusResponse:
    return await _poll_and_respond(payload.flow_id, request, principal, context)


@router.get("/status", response_model=CopilotDeviceStatusResponse)
async def copilot_device_flow_status(
    request: Request,
    flow_id: str = Query(alias="flowId", min_length=1, max_length=_FLOW_ID_MAX_LENGTH),
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: CopilotDeviceAuthContext = Depends(get_copilot_device_auth_context),
) -> CopilotDeviceStatusResponse:
    return await _poll_and_respond(flow_id, request, principal, context)
