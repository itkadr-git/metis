"""Sign-in onboarding of Cursor accounts over the deep-control login handshake.

Wires the isolated Cursor auth/usage client (`app.core.clients.cursor`) and
the existing `ProviderAccountOnboardingService` into an operator-facing
increment: the local autologin worker opens one login handshake
(`start_flow` -- a browser-facing login URL carrying a PKCE S256 challenge
and a request uuid), the login browser performs the email/password sign-in
(and any two-factor or verification step) on the Cursor hosts, and
`poll_flow` runs ONE bounded token-release poll per call. A released login is
proved against the existing current-period usage endpoint and only then
persisted through the encrypted onboarding path, storing the durable
access/refresh pair (+ the id token when upstream releases one) keyed by the
provider subject from the session JWT. No `crsr_...` API key is involved and
no authorization code is ever carried through a redirect.

Credential discipline (mirrors the Cursor client and the Grok device flow):

- the PKCE verifier and the request uuid never leave this module's memory:
  no response field, log line, or marker carries them, and the login URL
  published to the operator carries only the challenge and the uuid;
- token values exist only as in-flight client results and onboarding request
  arguments that the repository encrypts; every result carries identity and
  lifecycle state only;
- provider failures surface through the client's fixed credential-safe
  messages; upstream text, URLs (which carry the verifier) and transport
  details are never echoed.

Flow state is process-local and deliberately in-memory, separate from the
Grok device-flow store: a restart loses pending logins and the operator
simply starts a new one. The store is bounded by count and by expiry --
expired pending logins turn terminal lazily, and terminal flows are retained
only up to a small cap so flow records cannot accumulate.

The surface stays out of request routing, account selection, serving and any
token-refresh scheduling: wiring Cursor accounts into serving remains an
unimplemented, separate change (the durable refresh token renews through the
existing `refresh_ide_token` with the established public Cursor client id).
There is no dashboard REST surface here; the local autologin console is the
operator-facing increment.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import uuid as uuid_module
from collections.abc import Callable
from dataclasses import dataclass, field
from time import time
from typing import Final, Literal

from app.core.clients.cursor import (
    CursorClientError,
    CursorLoginPoll,
    build_login_deep_control_url,
    extract_cursor_account_claims,
    fetch_current_period_usage,
    poll_login_session,
)
from app.core.clients.oauth import generate_pkce_pair
from app.core.utils.request_id import get_request_id
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.errors import AccountProviderError
from app.modules.account_providers.onboarding import (
    ProviderAccountImport,
    ProviderAccountOnboardingService,
)
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.states import ProviderAccountState

logger = logging.getLogger(__name__)

CursorSignInFlowStatus = Literal["pending", "success", "expired", "rejected", "error"]
_TERMINAL_FLOW_STATUSES: Final[frozenset[str]] = frozenset({"success", "expired", "rejected", "error"})

# Provider identity this surface onboards for; the flow always talks to
# Cursor, so the provider key is fixed and never taken from a request.
_CURSOR_PROVIDER_KEY: Final[str] = ProviderKey.CURSOR.value

# Bounds for the process-local flow store: each pending flow holds a live
# PKCE verifier, and terminal flows are kept only for status re-reads.
_MAX_PENDING_FLOWS: Final[int] = 8
_MAX_STORED_FLOWS: Final[int] = 32
_MAX_RETAINED_TERMINAL_FLOWS: Final[int] = 16

# One login handshake stays open for the same wall-clock budget as the
# browser driver's run budget: past it the login URL is stale and the
# operator starts a new sign-in.
_LOGIN_BUDGET_SECONDS: Final[int] = 15 * 60
# Bounded token-release poll cadence: pending answers re-poll at a fixed
# interval; a rate-limited answer widens it once for the next poll.
_POLL_INTERVAL_SECONDS: Final[int] = 2
_POLL_RATE_LIMITED_INTERVAL_SECONDS: Final[int] = 10

# Fixed credential-safe messages: response-shape problems observed after the
# tokens were released, and the collapse of unexpected internal failures.
_MISSING_IDENTITY_MESSAGE: Final[str] = "Cursor login did not include an account identity"
_MISSING_REFRESH_MESSAGE: Final[str] = "Cursor login did not include a refresh token"
_INTERNAL_ERROR_MESSAGE: Final[str] = "Cursor sign-in onboarding failed; start a new sign-in"
_TRANSIENT_POLL_MESSAGE: Final[str] = "Could not reach the Cursor login service; retrying"
_REJECTED_MESSAGE: Final[str] = "Cursor login request was rejected or expired; start a new sign-in"
_EXPIRED_MESSAGE: Final[str] = "The Cursor login request expired before it was approved; start a new sign-in"
_UNKNOWN_FLOW_MESSAGE: Final[str] = "Unknown Cursor sign-in flow"
_CAPACITY_MESSAGE: Final[str] = "Too many pending Cursor sign-in flows; retry after one finishes"


class CursorSignInFlowError(Exception):
    """Base class for flow-store errors; messages are fixed and credential-safe."""


class CursorSignInFlowUnknownError(CursorSignInFlowError):
    """Raised for a flow id this process never issued or lost to a restart."""

    def __init__(self) -> None:
        super().__init__(_UNKNOWN_FLOW_MESSAGE)


class CursorSignInFlowCapacityError(CursorSignInFlowError):
    """Raised when starting a flow would exceed the bounded store's pending cap."""

    def __init__(self) -> None:
        super().__init__(_CAPACITY_MESSAGE)


@dataclass(slots=True)
class _CursorSignInFlow:
    """One sign-in flow's process-local state.

    `code_verifier` is the only secret here: it is excluded from the `repr`,
    and both it and the request uuid are cleared when the flow turns
    terminal. The login URL published to the operator is the only renderable
    fact and carries no secret (challenge and uuid only).
    """

    flow_id: str
    login_url: str
    request_uuid: str = field(repr=False)
    code_verifier: str = field(repr=False)
    expires_at: float
    poll_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    created_at: float = 0.0
    status: CursorSignInFlowStatus = "pending"
    error_message: str | None = None
    account_key: str | None = None
    account_created: bool | None = None
    account_previous_state: ProviderAccountState | None = None
    finished_at: float | None = None


@dataclass(frozen=True, slots=True)
class CursorSignInFlowStart:
    """Renderable facts of a freshly started sign-in flow (never the secrets)."""

    flow_id: str
    login_url: str
    expires_in_seconds: int


@dataclass(frozen=True, slots=True)
class CursorSignInFlowOutcome:
    """One poll's answer in domain terms.

    Pending carries the poll-interval hint and remaining lifetime; a terminal
    status carries its fixed safe message and, for success, the onboarded
    account's identity and lifecycle facts only. No field ever carries a
    token, the PKCE verifier, the request uuid, or provider response text.
    """

    status: CursorSignInFlowStatus
    flow_id: str
    error_message: str | None = None
    interval_seconds: int | None = None
    expires_in_seconds: int | None = None
    account_key: str | None = None
    account_created: bool | None = None
    account_previous_state: ProviderAccountState | None = None


class CursorSignInFlowStore:
    """Process-local, in-memory registry of Cursor sign-in flows.

    Deliberately in-memory and separate from the Grok device-flow store:
    nothing here touches the database, so a restart loses pending logins and
    an unknown flow id answers `CursorSignInFlowUnknownError` (restart-loss
    is the documented recovery). Pending flows expire lazily to the `expired`
    terminal on the next look, and terminal flows are pruned oldest-first past
    the retention cap, so the store stays bounded by count and expiry.

    Methods suffixed `_locked` MUST be called with `lock` held.
    """

    def __init__(self, *, clock: Callable[[], float] = time) -> None:
        self._lock = asyncio.Lock()
        self._flows: dict[str, _CursorSignInFlow] = {}
        self._clock = clock

    @property
    def lock(self) -> asyncio.Lock:
        return self._lock

    async def reset(self) -> None:
        """Drop every flow; used by tests to simulate a fresh process."""

        async with self._lock:
            self._flows.clear()

    def create_locked(self, login_url: str, request_uuid: str, code_verifier: str) -> _CursorSignInFlow:
        """Register a new pending flow, refusing when the bounded store is full."""

        now = self._clock()
        self._expire_and_prune_locked(now)
        pending_count = sum(1 for flow in self._flows.values() if flow.status == "pending")
        if pending_count >= _MAX_PENDING_FLOWS or len(self._flows) >= _MAX_STORED_FLOWS:
            raise CursorSignInFlowCapacityError()
        flow = _CursorSignInFlow(
            flow_id=secrets.token_urlsafe(12),
            login_url=login_url,
            request_uuid=request_uuid,
            code_verifier=code_verifier,
            expires_at=now + _LOGIN_BUDGET_SECONDS,
            created_at=now,
        )
        self._flows[flow.flow_id] = flow
        return flow

    def get_locked(self, flow_id: str) -> _CursorSignInFlow | None:
        """Resolve one flow by id, lazily expiring a pending flow past its deadline."""

        self._expire_and_prune_locked(self._clock())
        return self._flows.get(flow_id)

    def finish_error_locked(self, flow: _CursorSignInFlow, *, status: CursorSignInFlowStatus, message: str) -> None:
        """Turn a flow terminal with a fixed safe message, dropping its secrets."""

        flow.status = status
        flow.error_message = message
        flow.finished_at = self._clock()
        flow.code_verifier = ""
        flow.request_uuid = ""

    def finish_success_locked(
        self,
        flow: _CursorSignInFlow,
        *,
        account_key: str,
        created: bool,
        previous_state: ProviderAccountState | None,
    ) -> None:
        """Record the onboarding outcome, dropping the flow's secrets."""

        flow.status = "success"
        flow.error_message = None
        flow.account_key = account_key
        flow.account_created = created
        flow.account_previous_state = previous_state
        flow.finished_at = self._clock()
        flow.code_verifier = ""
        flow.request_uuid = ""

    def seconds_remaining_locked(self, flow: _CursorSignInFlow) -> int:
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


_CURSOR_SIGN_IN_FLOW_STORE = CursorSignInFlowStore()


class CursorSignInOnboardingService:
    """Sign-in onboarding of Cursor accounts into the provider account store.

    One bounded token-release poll per `poll_flow` call: the autologin worker
    drives the loop while the login browser signs in. A released login is
    proved through the usage endpoint and persisted once through the existing
    encrypted onboarding service, keyed by the stable provider subject, so
    duplicate subjects hit the existing duplicate-identity refusal instead of
    a second record, and a rerun of the same Cursor identity lands on the one
    existing row through the idempotent in-place update.
    """

    def __init__(
        self,
        onboarding: ProviderAccountOnboardingService,
        repository: ProviderAccountRepository,
        *,
        store: CursorSignInFlowStore = _CURSOR_SIGN_IN_FLOW_STORE,
    ) -> None:
        self._onboarding = onboarding
        self._repository = repository
        self._store = store

    async def start_flow(self) -> CursorSignInFlowStart:
        """Open one deep-control login handshake and register its bounded flow state."""

        code_verifier, code_challenge = generate_pkce_pair()
        request_uuid = str(uuid_module.uuid4())
        login_url = build_login_deep_control_url(code_challenge, request_uuid)
        async with self._store.lock:
            flow = self._store.create_locked(login_url, request_uuid, code_verifier)
        return CursorSignInFlowStart(
            flow_id=flow.flow_id,
            login_url=flow.login_url,
            expires_in_seconds=self._store.seconds_remaining_locked(flow),
        )

    async def poll_flow(self, flow_id: str) -> CursorSignInFlowOutcome:
        """Run one bounded token-release poll for the flow and report its outcome.

        A per-flow lock serializes concurrent callers without blocking
        unrelated flows. Once a caller completes the login, the others re-read
        and return its stored terminal outcome instead of spending the
        released tokens twice.
        """

        async with self._store.lock:
            flow = self._store.get_locked(flow_id)
            if flow is None:
                raise CursorSignInFlowUnknownError()
            if flow.status in _TERMINAL_FLOW_STATUSES:
                return self._outcome(flow)
        async with flow.poll_lock:
            async with self._store.lock:
                current = self._store.get_locked(flow_id)
                if current is None:
                    raise CursorSignInFlowUnknownError()
                if current is not flow or current.status in _TERMINAL_FLOW_STATUSES:
                    return self._outcome(current)
            poll = await self._poll_provider(flow)
            async with self._store.lock:
                current = self._store.get_locked(flow_id)
                if current is None:
                    raise CursorSignInFlowUnknownError()
                if current is not flow or current.status in _TERMINAL_FLOW_STATUSES:
                    return self._outcome(current)
                if isinstance(poll, str):
                    self._store.finish_error_locked(flow, status="error", message=poll)
                    return self._outcome(flow)
                if poll.status == "rate_limited":
                    return self._pending_outcome(flow, interval=_POLL_RATE_LIMITED_INTERVAL_SECONDS)
                if poll.status == "pending":
                    return self._pending_outcome(flow)
                return await self._complete_flow_locked(flow, poll)

    async def _poll_provider(self, flow: _CursorSignInFlow) -> CursorLoginPoll | str:
        """One bounded token-endpoint poll, mapped onto typed flow outcomes.

        Returns a fixed retryable-hint string for transient failures -- the
        flow stays pending and the login budget bounds the loop -- and never
        raises: definitive rejections come back as the terminal
        `_REJECTED_MESSAGE`. Neither message echoes the uuid, the verifier,
        or any transport text.
        """

        try:
            return await poll_login_session(flow.request_uuid, flow.code_verifier, allow_direct_egress=True)
        except CursorClientError as exc:
            # transport_error and 5xx stay retryable; every other upstream
            # rejection (400/401/403/410 and unknown codes) is definitive.
            if exc.code != "transport_error" and exc.status_code is not None and exc.status_code < 500:
                return _REJECTED_MESSAGE
            return _TRANSIENT_POLL_MESSAGE
        except Exception as exc:
            logger.error(
                "Cursor login poll failed request_id=%s exception_type=%s",
                get_request_id(),
                type(exc).__name__,
            )
            return _TRANSIENT_POLL_MESSAGE

    async def _complete_flow_locked(self, flow: _CursorSignInFlow, poll: CursorLoginPoll) -> CursorSignInFlowOutcome:
        """Persist one released login through the encrypted onboarding path.

        Called with the store lock held, which serializes concurrent polls of
        the same flow so the released tokens are onboarded exactly once. The
        tokens are proved against the usage endpoint before persistence: a
        failed proof or persistence turns the flow terminal and the operator
        starts a new sign-in (released tokens are never stored unproven).
        """

        tokens = poll.tokens
        if tokens is None:
            self._store.finish_error_locked(flow, status="error", message=_INTERNAL_ERROR_MESSAGE)
            return self._outcome(flow)
        claims = extract_cursor_account_claims(tokens.access_token)
        subject = claims.subject
        if not subject:
            self._store.finish_error_locked(flow, status="error", message=_MISSING_IDENTITY_MESSAGE)
            return self._outcome(flow)
        if not tokens.refresh_token.strip():
            self._store.finish_error_locked(flow, status="error", message=_MISSING_REFRESH_MESSAGE)
            return self._outcome(flow)
        try:
            await fetch_current_period_usage(tokens.access_token, allow_direct_egress=True)
            onboarded = await self._onboarding.onboard_account(
                ProviderAccountImport(
                    provider_key=_CURSOR_PROVIDER_KEY,
                    account_key=subject,
                    access_token=tokens.access_token,
                    refresh_token=tokens.refresh_token,
                    id_token=tokens.id_token,
                    email=claims.email,
                    display_name=claims.name,
                    identity_subject=subject,
                    access_expires_at=claims.expires_at,
                )
            )
        except AccountProviderError as exc:
            # Safe by contract: onboarding errors carry only provider keys,
            # account keys and state names, never credential values.
            self._store.finish_error_locked(flow, status="error", message=str(exc))
            return self._outcome(flow)
        except Exception as exc:
            logger.error(
                "Cursor sign-in onboarding failed request_id=%s exception_type=%s",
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

    def _pending_outcome(
        self, flow: _CursorSignInFlow, *, interval: int = _POLL_INTERVAL_SECONDS
    ) -> CursorSignInFlowOutcome:
        return CursorSignInFlowOutcome(
            status="pending",
            flow_id=flow.flow_id,
            interval_seconds=interval,
            expires_in_seconds=self._store.seconds_remaining_locked(flow),
        )

    def _outcome(self, flow: _CursorSignInFlow) -> CursorSignInFlowOutcome:
        if flow.status == "pending":
            return self._pending_outcome(flow)
        return CursorSignInFlowOutcome(
            status=flow.status,
            flow_id=flow.flow_id,
            error_message=flow.error_message,
            account_key=flow.account_key,
            account_created=flow.account_created,
            account_previous_state=flow.account_previous_state,
        )


__all__ = [
    "CursorSignInFlowCapacityError",
    "CursorSignInFlowError",
    "CursorSignInFlowOutcome",
    "CursorSignInFlowStart",
    "CursorSignInFlowStore",
    "CursorSignInFlowUnknownError",
    "CursorSignInOnboardingService",
]
