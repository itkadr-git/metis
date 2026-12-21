"""Sign-in onboarding of Gemini accounts over the Google authorization-code flow.

Wires the isolated Google (Gemini CLI) client (`app.core.clients.google_oauth`)
and the existing `ProviderAccountOnboardingService` into an operator-facing
increment: the local autologin worker opens one authorization flow
(`start_flow` -- the real Google authorization URL carrying a PKCE S256
challenge and a state value, with the manual
`codeassist.google.com/authcode` redirect), the login browser performs the
email/password sign-in (plus any two-factor or verification step) on the
Google hosts, and the driver hands the authorization code it finds on the
manual redirect page back to the worker, which runs `complete_flow` exactly
once. Completion is server-side: the code is exchanged with the flow's PKCE
verifier, a durable refresh token is required, the account identity is proved
against the existing userinfo endpoint, and only then are the tokens persisted
through the encrypted onboarding path, keyed by the Google subject.

Credential discipline (mirrors the Cursor sign-in service and the Google
client):

- the PKCE verifier and the state value never leave this module's memory: no
  response field, log line, or marker carries them, and the authorization URL
  published to the operator carries only the challenge and the state;
- the authorization code exists only as the driver's in-memory find result
  and the exchange call's argument; token values exist only as in-flight
  client results and onboarding request arguments that the repository
  encrypts; every result carries identity and lifecycle state only;
- provider failures surface through the Google client's fixed credential-safe
  messages; upstream error text, URLs and transport details are never echoed.

Flow state is process-local and deliberately in-memory, separate from the
Cursor sign-in store: a restart loses pending flows and the operator simply
starts a new one. The store is bounded by count and by expiry -- expired
pending flows turn terminal lazily, and terminal flows are retained only up
to a small cap so flow records cannot accumulate.

The surface stays out of request routing, account selection, serving and any
token-refresh scheduling: wiring the stored Google refresh token into serving
remains a separate change renewing through the existing `refresh_google_tokens`
grant. There is no dashboard REST surface here; the local autologin console is
the operator-facing increment.

Provider seams: the service resolves the provider key, the authorization-URL
builder, the code shape, the exchange entry point, the exchange-error mapping
and the fixed message table through overridable methods, plus an optional
callback-state gate (off here -- the manual code page carries no OAuth
state). `app.modules.account_providers.antigravity_auth` is the thin subclass
that supplies the Antigravity client identity and its loopback callback;
every default keeps the Gemini behavior byte-for-byte.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from time import time
from typing import Any, Final, Literal

from app.core.clients.google_oauth import (
    GoogleOAuthError,
    build_authorization_url,
    exchange_google_authorization_code,
    fetch_google_user_identity,
    generate_pkce_pair,
    generate_state,
)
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

GeminiSignInFlowStatus = Literal["pending", "success", "error"]
_TERMINAL_FLOW_STATUSES: Final[frozenset[str]] = frozenset({"success", "error"})

# Provider identity this surface onboards for; the flow always talks to
# Google, so the provider key is fixed and never taken from a request.
_GEMINI_PROVIDER_KEY: Final[str] = ProviderKey.GEMINI.value

# Bounds for the process-local flow store: each pending flow holds a live
# PKCE verifier, and terminal flows are kept only for status re-reads.
_MAX_PENDING_FLOWS: Final[int] = 8
_MAX_STORED_FLOWS: Final[int] = 32
_MAX_RETAINED_TERMINAL_FLOWS: Final[int] = 16

# One authorization flow stays open for the same wall-clock budget as the
# browser driver's run budget: past it the authorization URL is stale and the
# operator starts a new sign-in.
_AUTHORIZATION_BUDGET_SECONDS: Final[int] = 15 * 60

# The authorization code the browser hands over must fit Google's code shape;
# the browser seam already applies the same strict shape, so this is the
# service-side second gate before anything is spent on an exchange.
_AUTH_CODE_SHAPE: Final[re.Pattern[str]] = re.compile(r"4/[0-9A-Za-z_-]{20,512}")

# Fixed credential-safe messages: response-shape problems observed after the
# exchange succeeded, and the collapse of unexpected internal failures.
_MISSING_IDENTITY_MESSAGE: Final[str] = "Google userinfo did not include an account identity"
_MISSING_REFRESH_MESSAGE: Final[str] = "Google authorization did not include a refresh token"
_INTERNAL_ERROR_MESSAGE: Final[str] = "Google sign-in onboarding failed; start a new sign-in"
_UNKNOWN_FLOW_MESSAGE: Final[str] = "Unknown Google sign-in flow"
_CAPACITY_MESSAGE: Final[str] = "Too many pending Google sign-in flows; retry after one finishes"
_CODE_SHAPE_MESSAGE: Final[str] = "The found authorization code does not fit the expected shape; start a new sign-in"
_STATE_MISMATCH_MESSAGE: Final[str] = "The authorization callback did not match this sign-in flow; start a new sign-in"


class GeminiSignInFlowError(Exception):
    """Base class for flow-store errors; messages are fixed and credential-safe."""


class GeminiSignInFlowUnknownError(GeminiSignInFlowError):
    """Raised for a flow id this process never issued or lost to a restart."""

    def __init__(self) -> None:
        super().__init__(_UNKNOWN_FLOW_MESSAGE)


class GeminiSignInFlowCapacityError(GeminiSignInFlowError):
    """Raised when starting a flow would exceed the bounded store's pending cap."""

    def __init__(self) -> None:
        super().__init__(_CAPACITY_MESSAGE)


@dataclass(slots=True)
class _GeminiSignInFlow:
    """One sign-in flow's process-local state.

    `code_verifier` and `state` are the only secrets here: both are excluded
    from the `repr` and cleared when the flow turns terminal. The
    authorization URL published to the operator is the only renderable fact
    and carries no secret (challenge and state only).
    """

    flow_id: str
    authorization_url: str
    state_value: str = field(repr=False)
    code_verifier: str = field(repr=False)
    expires_at: float
    poll_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    created_at: float = 0.0
    status: GeminiSignInFlowStatus = "pending"
    error_code: str | None = None
    error_message: str | None = None
    account_key: str | None = None
    account_created: bool | None = None
    account_previous_state: ProviderAccountState | None = None
    finished_at: float | None = None


@dataclass(frozen=True, slots=True)
class GeminiSignInFlowStart:
    """Renderable facts of a freshly started sign-in flow (never the secrets)."""

    flow_id: str
    authorization_url: str
    expires_in_seconds: int


@dataclass(frozen=True, slots=True)
class GeminiSignInFlowOutcome:
    """One completion's answer in domain terms.

    A terminal status carries its fixed safe message and, for success, the
    onboarded account's identity and lifecycle facts only. No field ever
    carries a token, the PKCE verifier, the state value, the authorization
    code, or provider response text.
    """

    status: GeminiSignInFlowStatus
    flow_id: str
    error_code: str | None = None
    error_message: str | None = None
    account_key: str | None = None
    account_created: bool | None = None
    account_previous_state: ProviderAccountState | None = None


class GeminiSignInFlowStore:
    """Process-local, in-memory registry of Google sign-in flows.

    Deliberately in-memory and separate from the Cursor sign-in store:
    nothing here touches the database, so a restart loses pending flows and
    an unknown flow id answers `GeminiSignInFlowUnknownError` (restart-loss
    is the documented recovery). Pending flows expire lazily to the terminal
    state on the next look, and terminal flows are pruned oldest-first past
    the retention cap, so the store stays bounded by count and expiry.

    Methods suffixed `_locked` MUST be called with `lock` held.
    """

    def __init__(self, *, clock: Callable[[], float] = time) -> None:
        self._lock = asyncio.Lock()
        self._flows: dict[str, _GeminiSignInFlow] = {}
        self._clock = clock

    @property
    def lock(self) -> asyncio.Lock:
        return self._lock

    async def reset(self) -> None:
        """Drop every flow; used by tests to simulate a fresh process."""

        async with self._lock:
            self._flows.clear()

    def create_locked(self, authorization_url: str, state_value: str, code_verifier: str) -> _GeminiSignInFlow:
        """Register a new pending flow, refusing when the bounded store is full."""

        now = self._clock()
        self._expire_and_prune_locked(now)
        pending_count = sum(1 for flow in self._flows.values() if flow.status == "pending")
        if pending_count >= _MAX_PENDING_FLOWS or len(self._flows) >= _MAX_STORED_FLOWS:
            raise GeminiSignInFlowCapacityError()
        flow = _GeminiSignInFlow(
            flow_id=secrets.token_urlsafe(12),
            authorization_url=authorization_url,
            state_value=state_value,
            code_verifier=code_verifier,
            expires_at=now + _AUTHORIZATION_BUDGET_SECONDS,
            created_at=now,
        )
        self._flows[flow.flow_id] = flow
        return flow

    def get_locked(self, flow_id: str) -> _GeminiSignInFlow | None:
        """Resolve one flow by id, lazily expiring a pending flow past its deadline."""

        self._expire_and_prune_locked(self._clock())
        return self._flows.get(flow_id)

    def finish_error_locked(self, flow: _GeminiSignInFlow, *, error_code: str, message: str) -> None:
        """Turn a flow terminal with a fixed safe message, dropping its secrets."""

        flow.status = "error"
        flow.error_code = error_code
        flow.error_message = message
        flow.finished_at = self._clock()
        flow.code_verifier = ""
        flow.state_value = ""

    def finish_success_locked(
        self,
        flow: _GeminiSignInFlow,
        *,
        account_key: str,
        created: bool,
        previous_state: ProviderAccountState | None,
    ) -> None:
        """Record the onboarding outcome, dropping the flow's secrets."""

        flow.status = "success"
        flow.error_code = None
        flow.error_message = None
        flow.account_key = account_key
        flow.account_created = created
        flow.account_previous_state = previous_state
        flow.finished_at = self._clock()
        flow.code_verifier = ""
        flow.state_value = ""

    def seconds_remaining_locked(self, flow: _GeminiSignInFlow) -> int:
        return max(0, int(flow.expires_at - self._clock()))

    def _expire_and_prune_locked(self, now: float) -> None:
        for flow in self._flows.values():
            if flow.status == "pending" and flow.expires_at <= now:
                self.finish_error_locked(flow, error_code="expired", message=_EXPIRED_MESSAGE)
        terminal = sorted(
            (flow for flow in self._flows.values() if flow.status in _TERMINAL_FLOW_STATUSES),
            key=lambda flow: flow.finished_at or 0.0,
        )
        excess = len(terminal) - _MAX_RETAINED_TERMINAL_FLOWS
        for flow in terminal[: max(excess, 0)]:
            self._flows.pop(flow.flow_id, None)


_EXPIRED_MESSAGE: Final[str] = "The Google authorization flow expired before it completed; start a new sign-in"

_GEMINI_SIGN_IN_FLOW_STORE = GeminiSignInFlowStore()

# The bounded flow store is provider-neutral machinery (an authorization URL,
# a state value, a PKCE verifier and bounded retention); the Antigravity
# sign-in service keeps its own instance of the same class under this alias.
GoogleSignInFlowStore = GeminiSignInFlowStore


@dataclass(frozen=True, slots=True)
class _SignInMessages:
    """The fixed credential-safe messages one provider's sign-in service answers with."""

    missing_identity: str
    missing_refresh: str
    internal: str
    code_shape: str
    state_mismatch: str


class GeminiSignInOnboardingService:
    """Sign-in onboarding of Gemini accounts into the provider account store.

    `start_flow` opens one Google authorization flow over the unchanged
    client. `complete_flow` runs exactly once per flow -- it is called by the
    attempt worker's poll loop with the authorization code the browser driver
    found -- and walks the bounded, atomic path: exchange, refresh-token
    requirement, userinfo proof, encrypted subject-keyed persistence. Any
    failure turns the flow terminal and writes nothing, so a rerun of the
    same Google identity lands on the one existing row through the idempotent
    in-place update and duplicate subjects hit the existing duplicate-identity
    refusal instead of a second record.
    """

    def __init__(
        self,
        onboarding: ProviderAccountOnboardingService,
        repository: ProviderAccountRepository,
        *,
        store: GeminiSignInFlowStore = _GEMINI_SIGN_IN_FLOW_STORE,
    ) -> None:
        self._onboarding = onboarding
        self._repository = repository
        self._store = store

    async def start_flow(self) -> GeminiSignInFlowStart:
        """Open one Google authorization flow and register its bounded flow state."""

        code_verifier, code_challenge = generate_pkce_pair()
        state_value = generate_state()
        authorization_url = self._build_authorization_url(state=state_value, code_challenge=code_challenge)
        async with self._store.lock:
            flow = self._store.create_locked(authorization_url, state_value, code_verifier)
        return GeminiSignInFlowStart(
            flow_id=flow.flow_id,
            authorization_url=flow.authorization_url,
            expires_in_seconds=self._store.seconds_remaining_locked(flow),
        )

    async def complete_flow(self, flow_id: str, code: str, state: str | None = None) -> GeminiSignInFlowOutcome:
        """Exchange one browser-found authorization code and persist the result.

        ``state`` is the callback's OAuth state value for providers whose
        completion page carries one (the Gemini manual code page carries
        none); when the provider's gate is on, the value is compared with the
        flow's own state under the flow lock before anything is spent on an
        exchange.

        A per-flow lock serializes concurrent callers without blocking
        unrelated flows. Once a caller completes the flow, the others re-read
        and return its stored terminal outcome instead of spending anything
        twice; the code is consumed at most once because a terminal flow
        refuses a second completion.
        """

        async with self._store.lock:
            flow = self._store.get_locked(flow_id)
            if flow is None:
                raise GeminiSignInFlowUnknownError()
            if flow.status in _TERMINAL_FLOW_STATUSES:
                return self._outcome(flow)
        async with flow.poll_lock:
            async with self._store.lock:
                current = self._store.get_locked(flow_id)
                if current is None:
                    raise GeminiSignInFlowUnknownError()
                if current is not flow or current.status in _TERMINAL_FLOW_STATUSES:
                    return self._outcome(current)
                if not isinstance(code, str) or self._code_shape().fullmatch(code) is None:
                    self._store.finish_error_locked(
                        flow, error_code="code_rejected", message=self._messages().code_shape
                    )
                    return self._outcome(flow)
                if not self._callback_state_matches(flow, state):
                    self._store.finish_error_locked(
                        flow, error_code="state_mismatch", message=self._messages().state_mismatch
                    )
                    return self._outcome(flow)
            return await self._complete_flow_locked(flow, code)

    async def _complete_flow_locked(self, flow: _GeminiSignInFlow, code: str) -> GeminiSignInFlowOutcome:
        """Run the server-side completion path; every failure writes nothing.

        Called with the flow's poll lock held, which serializes concurrent
        completions of the same flow so the code is exchanged exactly once.
        """

        try:
            tokens = await self._exchange_authorization_code(code=code, code_verifier=flow.code_verifier)
        except Exception as exc:
            # The mapped errors are safe by contract: the client messages are
            # fixed repository constants, never server or transport text.
            mapped = self._map_exchange_error(exc)
            if mapped is None:
                logger.error(
                    "Google authorization exchange failed request_id=%s exception_type=%s",
                    get_request_id(),
                    type(exc).__name__,
                )
                return await self._finish_error(flow, error_code="google_error", message=self._messages().internal)
            error_code, message = mapped
            return await self._finish_error(flow, error_code=error_code, message=message)
        # The descriptor declares the required refresh profile; a response
        # without a durable refresh token never reaches the store.
        if not tokens.refresh_token or not tokens.refresh_token.strip():
            return await self._finish_error(
                flow, error_code="missing_refresh", message=self._messages().missing_refresh
            )
        try:
            identity = await self._fetch_user_identity(access_token=tokens.access_token)
        except GoogleOAuthError as exc:
            return await self._finish_error(flow, error_code="identity_failed", message=exc.message)
        except Exception as exc:
            logger.error(
                "Google userinfo proof failed request_id=%s exception_type=%s",
                get_request_id(),
                type(exc).__name__,
            )
            return await self._finish_error(flow, error_code="identity_failed", message=self._messages().internal)
        subject = identity.subject or ""
        if not subject.strip() or len(subject) > 512:
            return await self._finish_error(
                flow, error_code="identity_failed", message=self._messages().missing_identity
            )
        try:
            onboarded = await self._onboarding.onboard_account(
                ProviderAccountImport(
                    provider_key=self._provider_key(),
                    account_key=subject,
                    access_token=tokens.access_token,
                    refresh_token=tokens.refresh_token,
                    email=identity.email,
                    display_name=identity.name,
                    identity_subject=subject,
                    access_expires_at=tokens.expires_at,
                )
            )
        except AccountProviderError as exc:
            # Safe by contract: onboarding errors carry only provider keys,
            # account keys and state names, never credential values.
            return await self._finish_error(flow, error_code="onboarding_failed", message=str(exc))
        except Exception as exc:
            logger.error(
                "Google sign-in onboarding failed request_id=%s exception_type=%s",
                get_request_id(),
                type(exc).__name__,
            )
            return await self._finish_error(flow, error_code="onboarding_failed", message=_INTERNAL_ERROR_MESSAGE)
        async with self._store.lock:
            self._store.finish_success_locked(
                flow,
                account_key=subject,
                created=onboarded.created,
                previous_state=onboarded.previous_state,
            )
            return self._outcome(flow)

    async def _finish_error(self, flow: _GeminiSignInFlow, *, error_code: str, message: str) -> GeminiSignInFlowOutcome:
        """Turn the flow terminal under the store lock, dropping its secrets.

        Called with the flow's poll lock held; the store lock serializes the
        terminal write against concurrent status re-reads.
        """

        async with self._store.lock:
            current = self._store.get_locked(flow.flow_id)
            if current is None:
                raise GeminiSignInFlowUnknownError()
            if current is not flow or current.status in _TERMINAL_FLOW_STATUSES:
                return self._outcome(current)
            self._store.finish_error_locked(flow, error_code=error_code, message=message)
            return self._outcome(flow)

    # -- provider seams --------------------------------------------------------
    # Subclasses (the Antigravity sign-in) override these narrow facts only;
    # the completion pipeline, the bounded store and the atomic failure
    # behavior stay shared. Every default is the Gemini behavior above.

    def _provider_key(self) -> str:
        """The provider key every onboarding write is filed under."""

        return _GEMINI_PROVIDER_KEY

    def _build_authorization_url(self, *, state: str, code_challenge: str) -> str:
        """The authorization URL of this provider's own OAuth client identity."""

        return build_authorization_url(state=state, code_challenge=code_challenge)

    def _code_shape(self) -> re.Pattern[str]:
        """The strict shape the browser-found authorization code must fit."""

        return _AUTH_CODE_SHAPE

    def _callback_state_matches(self, flow: _GeminiSignInFlow, state: str | None) -> bool:
        """Whether the handed callback state belongs to this flow.

        The Gemini code page carries no OAuth state, so the gate stays off.
        """

        return True

    async def _exchange_authorization_code(self, *, code: str, code_verifier: str) -> Any:
        """Swap the browser-found code for tokens over this provider's client."""

        return await exchange_google_authorization_code(
            code=code, code_verifier=code_verifier, allow_direct_egress=True
        )

    def _map_exchange_error(self, exc: Exception) -> tuple[str, str] | None:
        """Map one exchange failure to its ``(code, message)`` answer.

        ``None`` means an unexpected internal failure: the caller logs the
        exception type and answers with the fixed internal message.
        """

        if isinstance(exc, GoogleOAuthError):
            if exc.code == "invalid_grant":
                return "code_rejected", exc.message
            return "google_error", exc.message
        return None

    async def _fetch_user_identity(self, *, access_token: str) -> Any:
        """Prove the account identity over the shared Google userinfo endpoint."""

        return await fetch_google_user_identity(access_token=access_token, allow_direct_egress=True)

    def _messages(self) -> _SignInMessages:
        """The provider's fixed credential-safe message table."""

        return _SignInMessages(
            missing_identity=_MISSING_IDENTITY_MESSAGE,
            missing_refresh=_MISSING_REFRESH_MESSAGE,
            internal=_INTERNAL_ERROR_MESSAGE,
            code_shape=_CODE_SHAPE_MESSAGE,
            state_mismatch=_STATE_MISMATCH_MESSAGE,
        )

    def _outcome(self, flow: _GeminiSignInFlow) -> GeminiSignInFlowOutcome:
        if flow.status == "pending":
            return GeminiSignInFlowOutcome(status="pending", flow_id=flow.flow_id)
        return GeminiSignInFlowOutcome(
            status=flow.status,
            flow_id=flow.flow_id,
            error_code=flow.error_code,
            error_message=flow.error_message,
            account_key=flow.account_key,
            account_created=flow.account_created,
            account_previous_state=flow.account_previous_state,
        )


__all__ = [
    "GeminiSignInFlowCapacityError",
    "GeminiSignInFlowError",
    "GeminiSignInFlowOutcome",
    "GeminiSignInFlowStart",
    "GeminiSignInFlowStore",
    "GeminiSignInFlowUnknownError",
    "GeminiSignInOnboardingService",
]
