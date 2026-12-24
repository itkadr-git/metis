"""Local autologin worker wiring for the xAI (Grok) provider sign-in.

Runs the existing local autologin attempt loop for a ``grok`` record: the
operator supplies email/password (and optionally a TOTP secret) once, and this
module automates the whole xAI device authorization in the login browser --
xAI sign-in, entering the device user code at the flow's verification URL, and
the authorize confirmation -- so no code is ever carried by hand.

Reuse discipline (no parallel product):

- attempt ownership, cancellation and the no-late-success checks stay in the
  existing :class:`~app.modules.autologin.local.worker.AttemptWorker`; this
  module only supplies the three callbacks (device-flow adapter, driver
  factory, onboarding link);
- the device flow itself is the existing
  :class:`~app.modules.account_providers.grok_auth.GrokDeviceOnboardingService`:
  ``start_flow`` opens one xAI device authorization and the worker-side adapter
  publishes its verification URL and user code to the autologin state;
  ``poll_flow`` runs ONE bounded xAI token poll per call and persists the
  durable access/refresh/id tokens ONLY through the existing encrypted
  provider onboarding, keyed by the provider subject. No token value ever
  reaches this module.
- the browser side is :class:`~app.modules.autologin.local.grok_driver.GrokSignInDriver`
  over the same ``BrowserAutomation`` protocol used by the ChatGPT driver.

Account key and rerun behavior are the Grok service's own contract, kept
unchanged: the account key is the provider subject carried by the xAI tokens,
and the duplicate-identity protection stays exactly as strict. A rerun of the
same autologin record that signs in the same xAI account therefore lands on
the same (provider, account key) row through the existing idempotent
onboarding path (``created=False``, fresh tokens replace the stored ones); a
rerun that signs in a different xAI account legitimately lands on its own row.
The autologin record's onboarding marker records the link (``provider`` +
``provider_account_key``) without touching the ChatGPT marker fields.

Credential discipline: no password, TOTP value, device code, or token is ever
logged, heartbeated, or written to the autologin state. The success summary
handed to the onboarding callback carries provider/account-key/lifecycle facts
only. The device code itself never leaves the Grok flow store.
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
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.grok_auth import (
    GrokDeviceFlowCapacityError,
    GrokDeviceFlowOutcome,
    GrokDeviceFlowStart,
    GrokDeviceFlowUnknownError,
    GrokDeviceOnboardingService,
)
from app.modules.account_providers.onboarding import ProviderAccountOnboardingService
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.autologin.local.driver import AttemptFailed, BrowserAutomation
from app.modules.autologin.local.grok_driver import GrokSignInDriver
from app.modules.autologin.local.grok_screens import FAIL_MSG as _GROK_FAIL_MESSAGES
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore
from app.modules.autologin.local.worker import AttemptWorker

GROK_AUTOLOGIN_PROVIDER: Final[str] = "grok"
GROK_PROVIDER_KEY: Final[str] = ProviderKey.GROK.value

# The hosts a Grok attempt's login browser may navigate to: the xAI device
# verification page and the xAI sign-in hosts. Records of the default provider
# keep the OpenAI sign-in pair (the browser agent client's built-in default).
GROK_BROWSER_HOSTS: Final[tuple[str, ...]] = ("accounts.x.ai", "auth.x.ai")

# Terminal flow outcomes mapped onto the driver's failure codes; messages fall
# back to these fixed credential-safe strings when the outcome carries none.
_FAILURE_CODES: Final[dict[str, str]] = {
    "expired": "device_expired",
    "denied": "authorization_denied",
    "error": "grok_error",
}
_FAILURE_MESSAGES: Final[dict[str, str]] = {
    "device_expired": "Код устройства xAI истёк до подтверждения авторизации. Запустите вход заново.",
    "authorization_denied": "Авторизация устройства отклонена на стороне xAI.",
    "grok_error": "Не удалось завершить вход xAI. Запустите вход заново.",
}
_CAPACITY_CODE: Final[str] = "flow_capacity"
_CAPACITY_MESSAGE: Final[str] = (
    "Слишком много незавершённых авторизаций xAI; запустите вход, когда одна из них завершится."
)
_POLL_INTERVAL_MAX_SECONDS = 30
_SUMMARY_MAX_BYTES = 16 * 1024


@dataclass(frozen=True, slots=True)
class LocalGrokDeviceFlow:
    """The attempt-local handle for one started xAI device flow.

    Only operator-safe facts (user code, verification URL, cadence); the
    device code itself stays inside the Grok flow store.
    """

    flow_id: str
    user_code: str
    verification_url: str
    interval_seconds: int
    expires_in_seconds: int


class GrokFlowService(Protocol):
    """The slice of ``GrokDeviceOnboardingService`` the worker adapter needs."""

    async def start_flow(self) -> GrokDeviceFlowStart: ...

    async def poll_flow(self, flow_id: str) -> GrokDeviceFlowOutcome: ...


type ServiceFactory = Callable[[], Any]  # async context manager yielding GrokFlowService


@asynccontextmanager
async def open_grok_onboarding_service() -> AsyncGenerator[GrokDeviceOnboardingService]:
    """One background session per context, mirroring the request-scoped context.

    The adapter opens one context per ``poll_flow`` call, so no ``AsyncSession``
    is shared across concurrent tasks: the browser driver and the poll loop run
    in separate tasks and only the poll loop touches the database.
    """

    async with get_background_session() as session:
        repository = ProviderAccountRepository(session, TokenEncryptor())
        yield GrokDeviceOnboardingService(ProviderAccountOnboardingService(repository), repository, session)


class LocalGrokDeviceOAuthFlow:
    """The attempt-worker ``DeviceOAuth`` adapter over the Grok flow service.

    ``start`` opens one xAI device flow and publishes the verification URL and
    user code to the attempt state (the same facts the dashboard already
    renders for the ChatGPT flow). ``poll`` drives one bounded ``poll_flow``
    call per loop iteration until the flow turns terminal; persistence happens
    inside the service, so a success here means the durable tokens are already
    stored. Returns a secret-free summary for the onboarding link callback.
    """

    def __init__(
        self,
        store: LocalAutologinStore,
        service_factory: ServiceFactory = open_grok_onboarding_service,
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
        """Start one flow and return the attempt-local handle.

        Typed ``Any`` to satisfy the worker's duck-typed ``DeviceOAuth``
        protocol, whose start is declared over the OpenAI ``DeviceCode``; the
        runtime handle is :class:`LocalGrokDeviceFlow`. ``route`` and
        ``allow_direct_egress`` are accepted for protocol parity: the xAI
        device flow's egress is fixed by the existing dashboard service.
        """
        if not self._owns(n, attempt_id):
            raise LocalAutologinConflictError("Autologin attempt is no longer owned")
        try:
            async with self._service_factory() as service:
                started = await service.start_flow()
        except GrokDeviceFlowCapacityError as exc:
            raise AttemptFailed(_CAPACITY_CODE, _CAPACITY_MESSAGE) from exc
        published = self._store.heartbeat_attempt(
            n,
            attempt_id,
            step="device_code",
            verification_url=started.verification_url,
            user_code=started.user_code,
            expires_at=self._clock() + started.expires_in_seconds,
        )
        if not published:
            raise LocalAutologinConflictError("Autologin attempt is no longer owned")
        return LocalGrokDeviceFlow(
            flow_id=started.flow_id,
            user_code=started.user_code,
            verification_url=started.verification_url,
            interval_seconds=started.interval_seconds,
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

        ``device`` is the :class:`LocalGrokDeviceFlow` handle ``start``
        returned, typed ``Any`` for the worker's ``DeviceOAuth`` protocol.
        """
        stored_expiry = self._store.load_state(n).get("expires_at")
        expires_at = (
            float(stored_expiry)
            if isinstance(stored_expiry, (int, float)) and not isinstance(stored_expiry, bool)
            else self._clock() + device.expires_in_seconds
        )
        interval = max(1, device.interval_seconds)
        while self._clock() < expires_at:
            if not self._store.heartbeat_attempt(n, attempt_id, step="device_poll"):
                raise LocalAutologinConflictError("Autologin attempt is no longer owned")
            try:
                async with self._service_factory() as service:
                    outcome = await service.poll_flow(device.flow_id)
            except GrokDeviceFlowUnknownError as exc:
                raise AttemptFailed("flow_lost", _GROK_FAIL_MESSAGES["flow_lost"]) from exc
            interval = max(1, min(outcome.interval_seconds or interval, _POLL_INTERVAL_MAX_SECONDS))
            if outcome.status == "pending":
                await self._sleep(interval)
                continue
            # No late success: the summary must only leave the adapter while
            # this exact attempt is still the owned one.
            if not self._owns(n, attempt_id):
                raise LocalAutologinConflictError("Autologin attempt is no longer owned")
            if outcome.status == "success":
                return _summary_bytes(outcome)
            code = _FAILURE_CODES.get(outcome.status, "grok_error")
            message = outcome.error_message or _FAILURE_MESSAGES.get(code, _FAILURE_MESSAGES["grok_error"])
            raise AttemptFailed(code, message)
        raise AttemptFailed(_FAILURE_CODES["expired"], _FAILURE_MESSAGES["device_expired"])


def _summary_bytes(outcome: GrokDeviceFlowOutcome) -> bytes:
    """Serialize the secret-free success facts for the onboarding link callback."""
    account_key = outcome.account_key or ""
    if not account_key.strip() or len(account_key) > 512:
        raise AttemptFailed("grok_error", _FAILURE_MESSAGES["grok_error"])
    return json.dumps(
        {
            "provider": GROK_PROVIDER_KEY,
            "account_key": account_key,
            "account_created": outcome.account_created,
        },
        ensure_ascii=False,
    ).encode("utf-8")


async def onboard_local_grok(store: LocalAutologinStore, n: int, raw: bytes) -> dict[str, Any]:
    """Link the onboarded Grok provider account to the autologin record.

    Persistence of the durable access/refresh/id tokens already happened
    inside the Grok service's completion, keyed by the provider subject; this
    callback only records the stable link on the autologin onboarding marker
    and keeps the record's email in step with the credentials used for the
    sign-in. The marker stores the account key identity only -- never a token.
    """

    if store.get_account(n) is None:
        raise LookupError("Autologin account not found")
    if not raw or len(raw) > _SUMMARY_MAX_BYTES:
        raise ValueError("Grok sign-in summary is empty or too large")
    try:
        summary = json.loads(raw)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("Grok sign-in summary is invalid") from exc
    if not isinstance(summary, dict) or summary.get("provider") != GROK_PROVIDER_KEY:
        raise ValueError("Grok sign-in summary is invalid")
    account_key = summary.get("account_key")
    if not isinstance(account_key, str) or not account_key.strip() or len(account_key) > 512:
        raise ValueError("Grok sign-in summary is invalid")
    email = str(store.load_credentials(n).get("email") or "").strip()
    if email:
        store.set_account_email(n, email)
    store.mark_onboarding(n, "done", provider=GROK_PROVIDER_KEY, provider_account_key=account_key)
    return {"provider": GROK_PROVIDER_KEY, "account_key": account_key}


def build_local_grok_attempt_worker(
    store: LocalAutologinStore,
    n: int,
    attempt_id: str,
    browser: BrowserAutomation,
    *,
    service_factory: ServiceFactory = open_grok_onboarding_service,
    route: ResolvedUpstreamRoute | None = None,
    route_resolver: Callable[[], Awaitable[ResolvedUpstreamRoute | None]] | None = None,
    allow_direct_egress: bool = False,
    oauth_clock: Callable[[], float] = time.time,
    oauth_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    driver_clock: Callable[[], float] = time.monotonic,
    driver_wall_clock: Callable[[], float] = time.time,
    driver_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    password_client_factory: Callable[[str], Any] | None = None,
) -> Any:
    """The attempt worker for one ``grok`` autologin attempt.

    Same ``AttemptWorker`` contract as the ChatGPT builder: the route settings
    are accepted for signature parity but the xAI device flow's egress is
    fixed by the existing dashboard service (shared session with the
    direct-egress opt-in), so they are carried for the adapter's protocol
    shape only.
    """

    oauth = LocalGrokDeviceOAuthFlow(store, service_factory, clock=oauth_clock, sleep=oauth_sleep)
    fallback = AttemptWorker(
        store,
        n,
        attempt_id,
        oauth,
        # AttemptWorker hands the driver factory the unwrapped user code; the
        # driver reads the stable verification URL from the attempt state.
        lambda user_code: GrokSignInDriver(
            store,
            n,
            attempt_id,
            browser,
            user_code,
            clock=driver_clock,
            wall_clock=driver_wall_clock,
            sleep=driver_sleep,
        ),
        lambda raw: onboard_local_grok(store, n, raw),
        route=route,
        route_resolver=route_resolver,
        allow_direct_egress=allow_direct_egress,
    )
    from app.modules.autologin.local.grok_password import GrokPasswordFirstWorker

    return GrokPasswordFirstWorker(
        store,
        n,
        attempt_id,
        fallback,
        client_factory=password_client_factory,
        service_factory=service_factory,
    )
