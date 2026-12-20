"""Local autologin worker wiring for the Cursor provider sign-in.

Runs the existing local autologin attempt loop for a ``cursor`` record: the
operator supplies email/password (and optionally a TOTP secret) once, and
this module automates the whole Cursor deep-control login in the login
browser -- the email/password sign-in, any two-factor or email verification
step, and the login approval -- so no code is ever carried by hand and no
``crsr_...`` API key is required.

Reuse discipline (no parallel product):

- attempt ownership, cancellation and the no-late-success checks stay in the
  existing :class:`~app.modules.autologin.local.worker.AttemptWorker`; this
  module only supplies the three callbacks (sign-in flow adapter, driver
  factory, onboarding link);
- the login handshake itself is the existing
  :class:`~app.modules.account_providers.cursor_auth.CursorSignInOnboardingService`:
  ``start_flow`` opens one deep-control login and the worker-side adapter
  publishes its login URL to the autologin state; ``poll_flow`` runs ONE
  bounded token-release poll per call and persists the durable
  access/refresh/id tokens ONLY through the existing encrypted provider
  onboarding, keyed by the provider subject. No token value ever reaches
  this module.
- the browser side is :class:`~app.modules.autologin.local.cursor_driver.CursorSignInDriver`
  over the same ``BrowserAutomation`` protocol used by the ChatGPT and Grok
  drivers.

Account key and rerun behavior are the Cursor service's own contract, kept
unchanged: the account key is the provider subject carried by the session
JWT, and the duplicate-identity protection stays exactly as strict. A rerun
of the same autologin record that signs in the same Cursor account therefore
lands on the same (provider, account key) row through the existing idempotent
onboarding path (``created=False``, fresh tokens replace the stored ones); a
rerun that signs in a different Cursor account legitimately lands on its own
row. The autologin record's onboarding marker records the link (``provider``
+ ``provider_account_key``) without touching the ChatGPT marker fields.

Credential discipline: no password, TOTP value, PKCE verifier, or token is
ever logged, heartbeated, or written to the autologin state. The success
summary handed to the onboarding callback carries provider/account-key
facts only; the published login URL carries the challenge and request uuid
(the same facts the login browser navigates to), never the verifier.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final, Protocol

from app.core.crypto import TokenEncryptor
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.db.session import get_background_session
from app.modules.account_providers.cursor_auth import (
    CursorSignInFlowCapacityError,
    CursorSignInFlowOutcome,
    CursorSignInFlowStart,
    CursorSignInFlowUnknownError,
    CursorSignInOnboardingService,
)
from app.modules.account_providers.onboarding import ProviderAccountOnboardingService
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.autologin.local.cursor_driver import CursorSignInDriver
from app.modules.autologin.local.driver import AttemptFailed, BrowserAutomation
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore
from app.modules.autologin.local.worker import AttemptWorker

CURSOR_AUTOLOGIN_PROVIDER: Final[str] = "cursor"

# The hosts a Cursor attempt's login browser may navigate to: the Cursor
# login host and its www alias. Records of the default provider keep the
# OpenAI sign-in pair (the browser agent client's built-in default), and a
# Grok record keeps the xAI pair.
CURSOR_BROWSER_HOSTS: Final[tuple[str, ...]] = (
    "cursor.com",
    "www.cursor.com",
    "accounts.spacexsi.com",
    "accounts.x.ai",
    "authenticator.cursor.sh",
)

# Terminal flow outcomes mapped onto the driver's failure codes.
_FAILURE_MESSAGES: Final[dict[str, str]] = {
    "login_expired": "Запрос входа Cursor истёк до подтверждения. Запустите вход заново.",
    "login_rejected": "Запрос входа Cursor отклонён. Запустите вход заново.",
    "cursor_error": "Не удалось завершить вход Cursor. Запустите вход заново.",
}
_FLOW_LOST_MESSAGE: Final[str] = "Данные авторизации потеряны при перезапуске процесса. Запустите вход заново."
_CAPACITY_CODE: Final[str] = "flow_capacity"
_CAPACITY_MESSAGE: Final[str] = (
    "Слишком много незавершённых входов Cursor; запустите вход, когда один из них завершится."
)
_POLL_INTERVAL_MAX_SECONDS = 10
_SUMMARY_MAX_BYTES = 16 * 1024
# Terminal flow statuses mapped onto the driver's failure codes; messages fall
# back to these fixed credential-safe strings when the outcome carries none.
_FAILURE_CODES: Final[dict[str, str]] = {
    "expired": "login_expired",
    "rejected": "login_rejected",
    "error": "cursor_error",
}


@dataclass(frozen=True, slots=True)
class LocalCursorLogin:
    """The attempt-local handle for one started deep-control login.

    Only operator-safe facts (login URL, cadence); the PKCE verifier and the
    request uuid stay inside the Cursor flow store.
    """

    flow_id: str
    login_url: str
    expires_in_seconds: int

    @property
    def user_code(self) -> str:
        """Protocol parity with the device-flow handles: no user code exists here.

        The attempt worker passes this to the driver factory; the Cursor
        driver reads the stable login URL from the attempt state instead.
        """

        return ""


class CursorFlowService(Protocol):
    """The slice of ``CursorSignInOnboardingService`` the worker adapter needs."""

    async def start_flow(self) -> CursorSignInFlowStart: ...

    async def poll_flow(self, flow_id: str) -> CursorSignInFlowOutcome: ...


type ServiceFactory = Callable[[], Any]  # async context manager yielding CursorFlowService


@asynccontextmanager
async def open_cursor_onboarding_service() -> AsyncGenerator[CursorSignInOnboardingService]:
    """One background session per context, mirroring the request-scoped context.

    The adapter opens one context per ``poll_flow`` call, so no ``AsyncSession``
    is shared across concurrent tasks: the browser driver and the poll loop run
    in separate tasks and only the poll loop touches the database.
    """

    async with get_background_session() as session:
        repository = ProviderAccountRepository(session, TokenEncryptor())
        yield CursorSignInOnboardingService(ProviderAccountOnboardingService(repository), repository)


class LocalCursorSignInFlow:
    """The attempt-worker ``DeviceOAuth`` adapter over the Cursor sign-in service.

    ``start`` opens one deep-control login and publishes the login URL to the
    attempt state (the fact the login browser navigates to). ``poll`` drives
    ONE bounded ``poll_flow`` call per loop iteration until the flow turns
    terminal; persistence happens inside the service, so a success here means
    the durable tokens are already stored. Returns a secret-free summary for
    the onboarding link callback.
    """

    def __init__(
        self,
        store: LocalAutologinStore,
        service_factory: ServiceFactory = open_cursor_onboarding_service,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._service_factory = service_factory
        self._clock = clock
        self._sleep = sleep

    def _owns(self, n: int, attempt_id: str) -> bool:
        return self._store.current_attempt() == {"n": n, "attempt_id": attempt_id}

    async def start(
        self,
        n: int,
        attempt_id: str,
        *,
        route: ResolvedUpstreamRoute | None = None,
        allow_direct_egress: bool = False,
    ) -> Any:
        """Start one login handshake and return the attempt-local handle.

        Typed ``Any`` to satisfy the worker's duck-typed ``DeviceOAuth``
        protocol, whose start is declared over the OpenAI ``DeviceCode``; the
        runtime handle is :class:`LocalCursorLogin`. ``route`` and
        ``allow_direct_egress`` are accepted for protocol parity: the Cursor
        sign-in service's egress is fixed by the existing client calls
        (direct-egress opt-in), like the Grok device flow's.
        """

        if not self._owns(n, attempt_id):
            raise LocalAutologinConflictError("Autologin attempt is no longer owned")
        try:
            async with self._service_factory() as service:
                started = await service.start_flow()
        except CursorSignInFlowCapacityError as exc:
            raise AttemptFailed(_CAPACITY_CODE, _CAPACITY_MESSAGE) from exc
        published = self._store.heartbeat_attempt(
            n,
            attempt_id,
            step="login_url",
            verification_url=started.login_url,
            expires_at=self._clock() + started.expires_in_seconds,
        )
        if not published:
            raise LocalAutologinConflictError("Autologin attempt is no longer owned")
        return LocalCursorLogin(
            flow_id=started.flow_id,
            login_url=started.login_url,
            expires_in_seconds=started.expires_in_seconds,
        )

    async def poll(
        self,
        n: int,
        attempt_id: str,
        device: Any,
        *,
        route: ResolvedUpstreamRoute | None = None,
        allow_direct_egress: bool = False,
    ) -> bytes:
        """Drive one bounded ``poll_flow`` per iteration until the flow is terminal.

        ``device`` is the :class:`LocalCursorLogin` handle ``start`` returned,
        typed ``Any`` for the worker's ``DeviceOAuth`` protocol, whose poll is
        declared over the OpenAI ``DeviceCode``.
        """

        stored_expiry = self._store.load_state(n).get("expires_at")
        expires_at = (
            float(stored_expiry)
            if isinstance(stored_expiry, (int, float)) and not isinstance(stored_expiry, bool)
            else self._clock() + device.expires_in_seconds
        )
        while self._clock() < expires_at:
            if not self._store.heartbeat_attempt(n, attempt_id, step="login_poll"):
                raise LocalAutologinConflictError("Autologin attempt is no longer owned")
            try:
                async with self._service_factory() as service:
                    outcome = await service.poll_flow(device.flow_id)
            except CursorSignInFlowUnknownError as exc:
                raise AttemptFailed("flow_lost", _FLOW_LOST_MESSAGE) from exc
            interval = max(1, min(outcome.interval_seconds or 2, _POLL_INTERVAL_MAX_SECONDS))
            if outcome.status == "pending":
                await self._sleep(interval)
                continue
            # No late success: the summary must only leave the adapter while
            # this exact attempt is still the owned one.
            if not self._owns(n, attempt_id):
                raise LocalAutologinConflictError("Autologin attempt is no longer owned")
            if outcome.status == "success":
                return _summary_bytes(outcome)
            code = _FAILURE_CODES.get(outcome.status, "cursor_error")
            raise AttemptFailed(code, outcome.error_message or _FAILURE_MESSAGES[code])
        raise AttemptFailed("login_expired", _FAILURE_MESSAGES["login_expired"])


def _summary_bytes(outcome: CursorSignInFlowOutcome) -> bytes:
    """Serialize the secret-free success facts for the onboarding link callback."""

    account_key = outcome.account_key or ""
    if not account_key.strip() or len(account_key) > 512:
        raise AttemptFailed("cursor_error", _FAILURE_MESSAGES["cursor_error"])
    return json.dumps(
        {
            "provider": CURSOR_AUTOLOGIN_PROVIDER,
            "account_key": account_key,
            "account_created": bool(outcome.account_created),
        },
        ensure_ascii=False,
    ).encode("utf-8")


async def onboard_local_cursor(store: LocalAutologinStore, n: int, raw: bytes) -> dict[str, Any]:
    """Link the onboarded Cursor provider account to the autologin record.

    Persistence of the durable access/refresh/id tokens already happened
    inside the Cursor service's completion, keyed by the provider subject;
    this callback only records the stable link on the autologin onboarding
    marker and keeps the record's email in step with the credentials used for
    the sign-in. The marker stores the account key identity only -- never a
    token.
    """

    if store.get_account(n) is None:
        raise LookupError("Autologin account not found")
    if not raw or len(raw) > _SUMMARY_MAX_BYTES:
        raise ValueError("Cursor sign-in summary is empty or too large")
    try:
        summary = json.loads(raw)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("Cursor sign-in summary is invalid") from exc
    if not isinstance(summary, dict) or summary.get("provider") != CURSOR_AUTOLOGIN_PROVIDER:
        raise ValueError("Cursor sign-in summary is invalid")
    account_key = summary.get("account_key")
    if not isinstance(account_key, str) or not account_key.strip() or len(account_key) > 512:
        raise ValueError("Cursor sign-in summary is invalid")
    email = str(store.load_credentials(n).get("email") or "").strip()
    if email:
        store.set_account_email(n, email)
    store.mark_onboarding(n, "done", provider=CURSOR_AUTOLOGIN_PROVIDER, provider_account_key=account_key)
    return {"provider": CURSOR_AUTOLOGIN_PROVIDER, "account_key": account_key}


def build_local_cursor_attempt_worker(
    store: LocalAutologinStore,
    n: int,
    attempt_id: str,
    browser: BrowserAutomation,
    *,
    service_factory: ServiceFactory = open_cursor_onboarding_service,
    route: ResolvedUpstreamRoute | None = None,
    route_resolver: Callable[[], Awaitable[ResolvedUpstreamRoute | None]] | None = None,
    allow_direct_egress: bool = False,
    oauth_clock: Callable[[], float] = time.time,
    oauth_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    driver_clock: Callable[[], float] = time.monotonic,
    driver_wall_clock: Callable[[], float] = time.time,
    driver_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> AttemptWorker:
    """The attempt worker for one ``cursor`` autologin attempt.

    Same ``AttemptWorker`` contract as the ChatGPT and Grok builders: the
    route settings are accepted for signature parity but the Cursor login's
    egress is fixed by the existing client calls (direct-egress opt-in), so
    they are carried for the adapter's protocol shape only.
    """

    oauth = LocalCursorSignInFlow(store, service_factory, clock=oauth_clock, sleep=oauth_sleep)
    return AttemptWorker(
        store,
        n,
        attempt_id,
        oauth,
        # AttemptWorker hands the driver factory the unwrapped user code; the
        # Cursor flow has none and the driver reads the stable login URL from
        # the attempt state.
        lambda user_code: CursorSignInDriver(
            store,
            n,
            attempt_id,
            browser,
            clock=driver_clock,
            wall_clock=driver_wall_clock,
            sleep=driver_sleep,
        ),
        lambda raw: onboard_local_cursor(store, n, raw),
        route=route,
        route_resolver=route_resolver,
        allow_direct_egress=allow_direct_egress,
    )
