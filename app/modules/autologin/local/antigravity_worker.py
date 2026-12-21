"""Local autologin worker wiring for the Antigravity provider sign-in.

Runs the existing local autologin attempt loop for an ``antigravity`` record:
the operator supplies the Google email/password (and optionally a TOTP
secret) once, and this module automates the whole Google authorization for
the Antigravity client identity in the login browser -- the email/password
sign-in, the account chooser, two-factor and email verification steps, the
consent page, and the read-out of the loopback callback's ``(code, state)``
pair -- so no code is ever carried by hand and no callback port is bound.

Reuse discipline (no parallel product):

- attempt ownership, cancellation and the no-late-success checks stay in the
  existing :class:`~app.modules.autologin.local.worker.AttemptWorker`; this
  module only supplies the three callbacks (flow adapter, driver factory,
  onboarding link);
- the authorization flow itself is the existing
  :class:`~app.modules.account_providers.antigravity_auth.AntigravitySignInOnboardingService`
  (the parameterized Google sign-in service): ``start_flow`` opens one Google
  authorization over the unchanged Antigravity client with its loopback
  callback redirect, the browser driver hands the found ``(code, state)``
  pair to this adapter's in-memory attempt-local handoff, and the poll loop
  passes it to ``complete_flow`` exactly once -- the strict state check, the
  exchange, the refresh-token requirement, the userinfo identity proof and
  the durable encrypted persistence all happen inside the service. No code,
  state, or token value ever reaches this module's memory beyond the bounded
  handoff slot.
- the browser side is
  :class:`~app.modules.autologin.local.antigravity_driver.AntigravitySignInDriver`
  over the same shared Google screen machine the Gemini sign-in uses.

This is deliberately not a device flow and not a general orchestration: the
completion seam is one attempt-local in-memory slot the driver writes and the
poll loop drains, so a cancelled poll loop cancels the exchange and no
loopback server exists. A restart loses the pending flow, and the operator
starts a new sign-in (the same recovery as the Gemini sign-in).

Account key and rerun behavior are the shared service's own contract, kept
unchanged: the account key is the Google subject read from the userinfo
endpoint, stored under the ``antigravity`` provider key, and the
duplicate-identity protection stays exactly as strict per provider (a Gemini
row and an Antigravity row for the same Google account stay two independent
records). A rerun of the same autologin record that signs in the same Google
account lands on the same (provider, account key) row through the existing
idempotent onboarding path (``created=False``, fresh tokens replace the
stored ones). The autologin record's onboarding marker records the link
(``provider`` + ``provider_account_key``) without touching the ChatGPT
marker fields.

Credential discipline: no password, TOTP value, PKCE verifier, state value,
authorization code, or token is ever logged, heartbeated, or written to the
autologin state. The success summary handed to the onboarding callback
carries provider/account-key/lifecycle facts only.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final

from app.core.crypto import TokenEncryptor
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.db.session import get_background_session
from app.modules.account_providers.antigravity_auth import AntigravitySignInOnboardingService
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.gemini_auth import (
    GeminiSignInFlowCapacityError,
    GeminiSignInFlowOutcome,
    GeminiSignInFlowUnknownError,
)
from app.modules.account_providers.onboarding import ProviderAccountOnboardingService
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.autologin.local.antigravity_driver import AntigravitySignInDriver
from app.modules.autologin.local.driver import AttemptFailed, BrowserAutomation
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore
from app.modules.autologin.local.worker import AttemptWorker

ANTIGRAVITY_AUTOLOGIN_PROVIDER: Final[str] = "antigravity"
ANTIGRAVITY_PROVIDER_KEY: Final[str] = ProviderKey.ANTIGRAVITY.value

# The only host this attempt's login browser navigates to itself: the Google
# authorization and sign-in host. The loopback callback is reached by Google's
# own redirect after consent (never by a driver ``goto``), and the token,
# userinfo and Cloud Code endpoints are server-side calls outside this
# allowlist.
ANTIGRAVITY_BROWSER_HOSTS: Final[tuple[str, ...]] = ("accounts.google.com",)

# Fixed failure messages for the terminal flow outcomes; the service's own
# messages are already fixed and credential-safe and are used verbatim.
_FLOW_LOST_MESSAGE: Final[str] = "Данные авторизации потеряны при перезапуске процесса. Запустите вход заново."
_CAPACITY_CODE: Final[str] = "flow_capacity"
_CAPACITY_MESSAGE: Final[str] = "Слишком много незавершённых входов; запустите вход, когда один из них завершится."
_EXPIRED_CODE: Final[str] = "callback_missing"
_EXPIRED_MESSAGE: Final[str] = "Авторизация Google не завершилась за отведённое время. Запустите вход заново."
_POLL_INTERVAL_SECONDS = 2
_SUMMARY_MAX_BYTES = 16 * 1024
_ANTIGRAVITY_ERROR: Final[str] = "Не удалось завершить вход Antigravity. Запустите вход заново."


@dataclass(frozen=True, slots=True)
class LocalAntigravityAuth:
    """The attempt-local handle for one started Google authorization flow.

    Only operator-safe facts (authorization URL, expiry); the PKCE verifier,
    the state value and the ``(code, state)`` pair handed over through
    :meth:`submit_code` never leave this attempt's memory.
    """

    flow_id: str
    authorization_url: str
    expires_in_seconds: int

    @property
    def user_code(self) -> str:
        """Protocol parity with the device-flow handles: no user code exists here.

        The attempt worker passes this to the driver factory; the Antigravity
        driver reads the stable authorization URL from the attempt state
        instead.
        """

        return ""


class _CallbackHandoff:
    """One attempt-local in-memory slot for the browser-found callback pair.

    The driver writes at most one pair; the poll loop drains it. No lock is
    needed: the driver task is the only writer and the poll task the only
    reader, and both belong to the same attempt. The slot is bounded to one
    pair, so a second ``submit_code`` call is refused instead of queueing
    stale values.
    """

    __slots__ = ("_pair",)

    def __init__(self) -> None:
        self._pair: tuple[str, str] | None = None

    def submit(self, code: str, state: str) -> bool:
        if self._pair is not None:
            return False
        if not isinstance(code, str) or not code.strip() or len(code) > 512:
            return False
        if not isinstance(state, str) or not state.strip() or len(state) > 512:
            return False
        self._pair = (code, state)
        return True

    def take(self) -> tuple[str, str] | None:
        pair, self._pair = self._pair, None
        return pair


type ServiceFactory = Callable[[], Any]  # async context manager yielding AntigravitySignInOnboardingService


@asynccontextmanager
async def open_antigravity_onboarding_service() -> AsyncGenerator[AntigravitySignInOnboardingService]:
    """One background session per context, mirroring the request-scoped context.

    The adapter opens one context per ``complete_flow`` call, so no
    ``AsyncSession`` is shared across concurrent tasks: the browser driver
    and the poll loop run in separate tasks and only the poll loop touches
    the database.
    """

    async with get_background_session() as session:
        repository = ProviderAccountRepository(session, TokenEncryptor())
        yield AntigravitySignInOnboardingService(ProviderAccountOnboardingService(repository), repository)


class LocalAntigravitySignInFlow:
    """The attempt-worker ``DeviceOAuth`` adapter over the Antigravity sign-in service.

    ``start`` opens one authorization flow and publishes the authorization
    URL to the attempt state (the fact the login browser navigates to).
    ``poll`` drains the in-memory callback handoff and, once the driver found
    the pair, runs ONE ``complete_flow`` call whose state gate, exchange and
    persistence happen inside the service. Returns a secret-free summary for
    the onboarding link callback.
    """

    def __init__(
        self,
        store: LocalAutologinStore,
        service_factory: ServiceFactory = open_antigravity_onboarding_service,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._service_factory = service_factory
        self._clock = clock
        self._sleep = sleep
        self._handoff = _CallbackHandoff()
        self._handle: LocalAntigravityAuth | None = None

    def _owns(self, n: int, attempt_id: str) -> bool:
        return self._store.current_attempt() == {"n": n, "attempt_id": attempt_id}

    def submit_code(self, code: str, state: str) -> bool:
        """The driver's completion seam: store the found pair for the poll loop.

        Returns ``False`` when the attempt has no running flow or a pair was
        already handed over; the values are never logged or persisted here.
        """

        if self._handle is None:
            return False
        return self._handoff.submit(code, state)

    async def start(
        self,
        n: int,
        attempt_id: str,
        *,
        route: ResolvedUpstreamRoute | None = None,
        allow_direct_egress: bool = False,
    ) -> Any:
        """Start one authorization flow and return the attempt-local handle.

        Typed ``Any`` for the worker's duck-typed ``DeviceOAuth`` protocol;
        the runtime handle is :class:`LocalAntigravityAuth`.

        ``route`` and ``allow_direct_egress`` are accepted for protocol
        parity: the Antigravity exchange's egress is fixed by the existing
        client calls (direct-egress opt-in), like the Gemini sign-in
        service's.
        """

        if not self._owns(n, attempt_id):
            raise LocalAutologinConflictError("Autologin attempt is no longer owned")
        try:
            async with self._service_factory() as service:
                started = await service.start_flow()
        except GeminiSignInFlowCapacityError as exc:
            raise AttemptFailed(_CAPACITY_CODE, _CAPACITY_MESSAGE) from exc
        published = self._store.heartbeat_attempt(
            n,
            attempt_id,
            step="authorization_url",
            verification_url=started.authorization_url,
            expires_at=self._clock() + started.expires_in_seconds,
        )
        if not published:
            raise LocalAutologinConflictError("Autologin attempt is no longer owned")
        handle = LocalAntigravityAuth(
            flow_id=started.flow_id,
            authorization_url=started.authorization_url,
            expires_in_seconds=started.expires_in_seconds,
        )
        self._handle = handle
        return handle

    async def poll(
        self,
        n: int,
        attempt_id: str,
        device: Any,
        *,
        route: ResolvedUpstreamRoute | None = None,
        allow_direct_egress: bool = False,
    ) -> bytes:
        """Wait bounded for the browser driver's pair and complete the flow once.

        ``device`` is the :class:`LocalAntigravityAuth` handle ``start``
        returned, typed ``Any`` for the worker's duck-typed ``DeviceOAuth``
        protocol, whose poll is declared over the OpenAI ``DeviceCode``. The
        completion runs in this loop's task -- the only database-touching
        task of the attempt -- so a cancellation cancels the exchange, and a
        summary only leaves the adapter while this exact attempt is still the
        owned one.
        """

        stored_expiry = self._store.load_state(n).get("expires_at")
        expires_at = (
            float(stored_expiry)
            if isinstance(stored_expiry, (int, float)) and not isinstance(stored_expiry, bool)
            else self._clock() + device.expires_in_seconds
        )
        while self._clock() < expires_at:
            if not self._store.heartbeat_attempt(n, attempt_id, step="callback_poll"):
                raise LocalAutologinConflictError("Autologin attempt is no longer owned")
            pair = self._handoff.take()
            if pair is not None:
                code, state = pair
                try:
                    async with self._service_factory() as service:
                        outcome = await service.complete_flow(device.flow_id, code, state)
                except GeminiSignInFlowUnknownError as exc:
                    raise AttemptFailed("flow_lost", _FLOW_LOST_MESSAGE) from exc
                if outcome.status == "success":
                    # No late success: the summary must only leave the adapter
                    # while this exact attempt is still the owned one.
                    if not self._owns(n, attempt_id):
                        raise LocalAutologinConflictError("Autologin attempt is no longer owned")
                    return _summary_bytes(outcome)
                if outcome.status == "pending":
                    # The service answers pending only for a re-read race; the
                    # flow stays pending and the loop keeps waiting.
                    await self._sleep(_POLL_INTERVAL_SECONDS)
                    continue
                raise AttemptFailed(
                    outcome.error_code or "antigravity_error", outcome.error_message or _ANTIGRAVITY_ERROR
                )
            await self._sleep(_POLL_INTERVAL_SECONDS)
        raise AttemptFailed(_EXPIRED_CODE, _EXPIRED_MESSAGE)


def _summary_bytes(outcome: GeminiSignInFlowOutcome) -> bytes:
    """Serialize the secret-free success facts for the onboarding link callback."""

    account_key = outcome.account_key or ""
    if not account_key.strip() or len(account_key) > 512:
        raise AttemptFailed("antigravity_error", _ANTIGRAVITY_ERROR)
    return json.dumps(
        {
            "provider": ANTIGRAVITY_PROVIDER_KEY,
            "account_key": account_key,
            "account_created": bool(outcome.account_created),
        },
        ensure_ascii=False,
    ).encode("utf-8")


async def onboard_local_antigravity(store: LocalAutologinStore, n: int, raw: bytes) -> dict[str, Any]:
    """Link the onboarded Antigravity provider account to the autologin record.

    Persistence of the durable access/refresh tokens already happened inside
    the service's completion, keyed by the Google subject under the
    ``antigravity`` provider key; this callback only records the stable link
    on the autologin onboarding marker and keeps the record's email in step
    with the credentials used for the sign-in. The marker stores the account
    key identity only -- never a token.
    """

    if store.get_account(n) is None:
        raise LookupError("Autologin account not found")
    if not raw or len(raw) > _SUMMARY_MAX_BYTES:
        raise ValueError("Antigravity sign-in summary is empty or too large")
    try:
        summary = json.loads(raw)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("Antigravity sign-in summary is invalid") from exc
    if not isinstance(summary, dict) or summary.get("provider") != ANTIGRAVITY_PROVIDER_KEY:
        raise ValueError("Antigravity sign-in summary is invalid")
    account_key = summary.get("account_key")
    if not isinstance(account_key, str) or not account_key.strip() or len(account_key) > 512:
        raise ValueError("Antigravity sign-in summary is invalid")
    email = str(store.load_credentials(n).get("email") or "").strip()
    if email:
        store.set_account_email(n, email)
    store.mark_onboarding(n, "done", provider=ANTIGRAVITY_PROVIDER_KEY, provider_account_key=account_key)
    return {"provider": ANTIGRAVITY_PROVIDER_KEY, "account_key": account_key}


def build_local_antigravity_attempt_worker(
    store: LocalAutologinStore,
    n: int,
    attempt_id: str,
    browser: BrowserAutomation,
    *,
    service_factory: ServiceFactory = open_antigravity_onboarding_service,
    route: ResolvedUpstreamRoute | None = None,
    route_resolver: Callable[[], Awaitable[ResolvedUpstreamRoute | None]] | None = None,
    allow_direct_egress: bool = False,
    oauth_clock: Callable[[], float] = time.time,
    oauth_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    driver_clock: Callable[[], float] = time.monotonic,
    driver_wall_clock: Callable[[], float] = time.time,
    driver_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> AttemptWorker:
    """The attempt worker for one ``antigravity`` autologin attempt.

    Same ``AttemptWorker`` contract as the ChatGPT, Grok, Cursor and Gemini
    builders: the route settings are accepted for signature parity but the
    Antigravity exchange's egress is fixed by the existing client calls
    (direct-egress opt-in), so they are carried for the adapter's protocol
    shape only.
    """

    oauth = LocalAntigravitySignInFlow(store, service_factory, clock=oauth_clock, sleep=oauth_sleep)
    return AttemptWorker(
        store,
        n,
        attempt_id,
        oauth,
        # AttemptWorker hands the driver factory the unwrapped user code; the
        # Antigravity flow has none and the driver reads the stable
        # authorization URL from the attempt state, handing the found
        # ``(code, state)`` callback pair back through the adapter's
        # in-memory slot.
        lambda user_code: AntigravitySignInDriver(
            store,
            n,
            attempt_id,
            browser,
            submit_code=oauth.submit_code,
            clock=driver_clock,
            wall_clock=driver_wall_clock,
            sleep=driver_sleep,
        ),
        lambda raw: onboard_local_antigravity(store, n, raw),
        route=route,
        route_resolver=route_resolver,
        allow_direct_egress=allow_direct_egress,
    )
