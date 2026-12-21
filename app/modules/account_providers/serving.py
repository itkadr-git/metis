"""Replica-local serving selection and failure health over the provider account store.

Dormant first increment of provider request serving: the pool can pick one
ACTIVE account of a provider for a caller that already decided to serve that
provider, and it can cool a failing account down for a bounded time. Nothing
in request routing, the existing ChatGPT LoadBalancer or any public API
imports this module -- wiring a provider's accounts into serving is a later
provider-integration change.

Everything here is replica-local by construction: rotation and cooldown
tables live in this object's memory, keyed by the (provider key, account key)
identity, and are never written to the database -- no schema migration, no
cross-replica claim, no refresh single-flight. Time is read only through the
injected `Clock`, so fairness and cooldown expiry are deterministic under a
substituted clock, and `last_refresh` is never read as a usage signal.

Credentials exist only inside the `ServingLease` returned for the single
record `acquire` selected: losing candidates are never decrypted, and neither
the lease nor any pool error carries plaintext or ciphertext in its text, so
tokens cannot leak through logs or error messages.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum, unique
from typing import Final

from cryptography.fernet import InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import REAL_CLOCK, Clock
from app.core.crypto import TokenEncryptor
from app.core.utils.time import to_utc_naive
from app.modules.account_providers.descriptors import ProviderDescriptor, ProviderKey
from app.modules.account_providers.errors import AccountProviderError
from app.modules.account_providers.registry import DEFAULT_REGISTRY, ProviderRegistry
from app.modules.account_providers.repository import ProviderAccountCredentials, ProviderAccountRepository
from app.modules.account_providers.states import ProviderAccountState

DEFAULT_COOLDOWN: Final[timedelta] = timedelta(seconds=30.0)
MAX_COOLDOWN: Final[timedelta] = timedelta(minutes=10.0)
COOLDOWN_BACKOFF: Final[float] = 2.0

_NEVER_COOLED: Final[float] = float("-inf")
# Selection order key: (monotonic stamp, per-pool ordinal). The ordinal keeps
# least-recently-served ordering strict even when the injected clock stands
# still between selections.
_NEVER_SELECTED: Final[tuple[float, int]] = (float("-inf"), -1)


@unique
class ServingFailureKind(str, Enum):
    """Failure classes a serving caller may report for one acquired account."""

    TRANSIENT = "transient"
    RATE_LIMITED = "rate_limited"
    QUOTA_EXHAUSTED = "quota_exhausted"


_FAILURE_COOLDOWN_WEIGHTS: Final[Mapping[ServingFailureKind, float]] = {
    ServingFailureKind.TRANSIENT: 1.0,
    ServingFailureKind.RATE_LIMITED: 2.0,
    ServingFailureKind.QUOTA_EXHAUSTED: 4.0,
}


@dataclass(frozen=True, slots=True)
class ServingLease:
    """One acquired account with its decrypted credentials, for one upstream use.

    The credential and compare-and-set guard fields are excluded from the
    dataclass repr on purpose: `str(lease)` and `repr(lease)` -- and therefore
    any log line or f-string -- render identity only. The guard fields carry
    the stored bytes and last-refresh this lease was acquired against;
    `report_auth_rejected` uses them so a stale lease can never overwrite a
    fresher reimport or an operator pause.
    """

    provider_key: str
    account_key: str
    credentials: ProviderAccountCredentials = field(repr=False)
    expected_access_token_encrypted: bytes = field(repr=False)
    expected_last_refresh: datetime = field(repr=False)
    access_expires_at: datetime | None = field(default=None, repr=False)
    provider_project_id: str | None = field(default=None, repr=False)

    @property
    def identity(self) -> tuple[str, str]:
        """Opaque (provider key, account key) pair this lease was acquired for."""

        return (self.provider_key, self.account_key)


class ProviderServingPool:
    """Replica-local selection and failure health over ACTIVE provider accounts.

    The pool reads the store through `ProviderAccountRepository` and keeps its
    rotation and cooldown tables in memory, so every instance is one replica's
    view: two replicas share nothing, cooldowns never reach the database, and
    account rows keep carrying durable lifecycle state only. Selection is
    deterministic least-recently-served with an identity tie-break under the
    injected clock. Disconnects and idle ends of an upstream use are
    release-equivalent: only an explicit failure report cools an account.
    """

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession],
        encryptor: TokenEncryptor,
        *,
        clock: Clock = REAL_CLOCK,
        registry: ProviderRegistry = DEFAULT_REGISTRY,
        base_cooldown: timedelta = DEFAULT_COOLDOWN,
        max_cooldown: timedelta = MAX_COOLDOWN,
        backoff: float = COOLDOWN_BACKOFF,
    ) -> None:
        if base_cooldown <= timedelta(0):
            raise ValueError("base_cooldown must be positive")
        if max_cooldown < base_cooldown:
            raise ValueError("max_cooldown must not be smaller than base_cooldown")
        if backoff < 1.0:
            raise ValueError("backoff must never shrink a cooldown")
        self._session_factory = session_factory
        self._encryptor = encryptor
        self._clock = clock
        self._registry = registry
        self._base_cooldown = base_cooldown
        self._max_cooldown = max_cooldown
        self._backoff = backoff
        self._last_served: dict[tuple[str, str], tuple[float, int]] = {}
        self._selection_ordinal = 0
        self._cooldown_until: dict[tuple[str, str], float] = {}
        self._failure_streaks: dict[tuple[str, str], int] = {}

    def _provider_value(self, provider: ProviderDescriptor | ProviderKey | str) -> str:
        """Resolve a descriptor, enum member or raw key onto its registry-validated value."""

        key = provider.key if isinstance(provider, ProviderDescriptor) else provider
        return self._registry.get(key).key.value

    async def acquire(self, provider: ProviderDescriptor | ProviderKey | str) -> ServingLease | None:
        """Select one ACTIVE account of `provider`, or `None` when none can serve.

        Candidates are the provider's store rows whose lifecycle state is
        ACTIVE and whose cooldown has expired under the injected clock; the
        least-recently-served candidate wins -- ordered by the clock stamp of
        its last selection, then by a per-pool selection ordinal, so fairness
        holds even when the clock stands still, with unserved accounts
        falling back to account-key order for determinism. Only the winner's
        credentials are decrypted. When every ACTIVE row is cooling down, the
        answer is `None` -- a cooling pool is an empty answer, never an error.
        """

        provider_value = self._provider_value(provider)
        async with self._session_factory() as session:
            repo = ProviderAccountRepository(session, self._encryptor, registry=self._registry)
            now = self._clock.monotonic()
            eligible = [
                row
                for row in await repo.list(provider_value)
                if repo.to_snapshot(row).state is ProviderAccountState.ACTIVE
                and self._cooldown_until.get((provider_value, row.account_key), _NEVER_COOLED) <= now
            ]
            if not eligible:
                return None
            row = min(
                eligible,
                key=lambda candidate: (
                    self._last_served.get((provider_value, candidate.account_key), _NEVER_SELECTED),
                    candidate.account_key,
                ),
            )
            self._selection_ordinal += 1
            self._last_served[(provider_value, row.account_key)] = (now, self._selection_ordinal)
            try:
                credentials = repo.decrypt_credentials(row)
            except InvalidToken:
                raise AccountProviderError(
                    f"provider {provider_value!r} account {row.account_key!r} credentials "
                    "cannot be decrypted for serving"
                ) from None
            return ServingLease(
                provider_key=provider_value,
                account_key=row.account_key,
                credentials=credentials,
                expected_access_token_encrypted=row.access_token_encrypted,
                expected_last_refresh=row.last_refresh,
                access_expires_at=row.access_expires_at,
                provider_project_id=row.provider_project_id,
            )

    async def persist_rotation(
        self,
        lease: ServingLease,
        *,
        access_token: str,
        refresh_token: str | None,
        access_expires_at: datetime,
    ) -> ServingLease | None:
        """Commit a successful refresh, without changing selection or health."""

        expires_at = to_utc_naive(access_expires_at)
        async with self._session_factory() as session:
            repo = ProviderAccountRepository(session, self._encryptor, registry=self._registry)
            generation = await repo.rotate_credentials_if_unchanged(
                lease.provider_key,
                lease.account_key,
                expected_access_token_encrypted=lease.expected_access_token_encrypted,
                expected_last_refresh=lease.expected_last_refresh,
                access_token=access_token,
                refresh_token=refresh_token,
                access_expires_at=expires_at,
            )
        if generation is None:
            return None
        encrypted_access, refreshed_at = generation
        return ServingLease(
            provider_key=lease.provider_key,
            account_key=lease.account_key,
            credentials=ProviderAccountCredentials(
                access_token=access_token,
                refresh_token=lease.credentials.refresh_token if refresh_token is None else refresh_token,
                id_token=lease.credentials.id_token,
            ),
            expected_access_token_encrypted=encrypted_access,
            expected_last_refresh=refreshed_at,
            access_expires_at=expires_at,
            provider_project_id=lease.provider_project_id,
        )

    def report_success(self, lease: ServingLease) -> None:
        """Clear the lease's account failure health; success never cools down."""

        self._failure_streaks.pop(lease.identity, None)
        self._cooldown_until.pop(lease.identity, None)

    def report_failure(self, lease: ServingLease, kind: ServingFailureKind) -> timedelta:
        """Cool the lease's account down for a bounded, growing delay.

        Transient, rate-limit and quota failures all cool only the reported
        identity, on this replica only. The first failure applies the kind's
        weighted base delay, each further failure without an intervening
        success multiplies it by `backoff`, and the delay is capped at
        `max_cooldown`. Returns the applied cooldown.
        """

        identity = lease.identity
        streak = self._failure_streaks.get(identity, 0) + 1
        self._failure_streaks[identity] = streak
        delay = min(
            self._base_cooldown * _FAILURE_COOLDOWN_WEIGHTS[kind] * (self._backoff ** (streak - 1)),
            self._max_cooldown,
        )
        now = self._clock.monotonic()
        self._cooldown_until[identity] = max(now, self._cooldown_until.get(identity, now)) + delay.total_seconds()
        return delay

    def cooldown_remaining(self, provider: ProviderDescriptor | ProviderKey | str, account_key: str) -> timedelta:
        """Remaining cooldown of one account on this replica; zero when eligible."""

        provider_value = self._provider_value(provider)
        remaining = self._cooldown_until.get((provider_value, account_key), 0.0) - self._clock.monotonic()
        return timedelta(seconds=max(0.0, remaining))

    def release(self, lease: ServingLease) -> None:
        """End one acquired lease with no health effect.

        Releasing -- like a disconnect or an idle end of the upstream use --
        is bookkeeping only: it neither cools the account down nor credits it.
        Only `report_failure` and an applied `report_auth_rejected` change
        health.
        """

        return None

    async def report_auth_rejected(self, lease: ServingLease) -> bool:
        """Move the lease's account ACTIVE -> REAUTH_REQUIRED when nothing moved first.

        The write is the repository's conditional transition: it applies only
        when the stored row is still ACTIVE and still carries the credential
        ciphertext and last-refresh captured at acquire time, so a fresher
        reimport or an operator pause wins and the stale report is dropped.
        Returns whether the transition applied; `False` is not an error and
        never penalizes the account on this replica.
        """

        async with self._session_factory() as session:
            repo = ProviderAccountRepository(session, self._encryptor, registry=self._registry)
            applied = await repo.mark_reauth_required_if_unchanged(
                lease.provider_key,
                lease.account_key,
                expected_access_token_encrypted=lease.expected_access_token_encrypted,
                expected_last_refresh=lease.expected_last_refresh,
            )
        if applied:
            self._cooldown_until.pop(lease.identity, None)
            self._failure_streaks.pop(lease.identity, None)
        return applied
