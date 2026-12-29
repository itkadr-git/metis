"""Replica-local serving selection and failure health over the provider account store.

The pool selects an active account for a provider chosen by the caller.
Grok claims exclusive use through settlement, independently of the source's
concurrency limit. Other callers may continue to use nonexclusive selection.

Slots, rotation, preferences and cooldowns are replica-local. Grok, Cursor
and Gemini leases also carry a snapshot of the routing decision for the request
log. The pool never reads request history to select an account. Time comes from the injected
`Clock`; `last_refresh` is never read as a usage signal.

Credentials exist only inside the `ServingLease` returned for the single
record `acquire` selected: losing candidates are never decrypted, and neither
the lease nor any pool error carries plaintext or ciphertext in its text, so
tokens cannot leak through logs or error messages.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum, unique
from hashlib import sha256
from typing import Final, Literal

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


class ServingAccountsBusy(AccountProviderError):
    """Eligible accounts exist, but another request holds each one."""


_MAX_SERVING_PREFERENCES: Final = 4096
_MAX_PROJECT_HISTORY: Final = 4096


def _gemini_scope(provider: str, project: str | None, model: str | None) -> tuple[str, str] | None:
    if provider == ProviderKey.GEMINI.value and project and model:
        return project, model
    return None


@dataclass(frozen=True, slots=True)
class _ProjectCooldown:
    until: float
    streak: int


@dataclass(frozen=True, slots=True)
class ServingPreference:
    key: bytes = field(repr=False)
    max_age_seconds: int


@dataclass(frozen=True, slots=True)
class _PreferenceBinding:
    account_key: str
    last_success: float
    max_age_seconds: int


@dataclass(frozen=True, slots=True)
class _PreferenceUpdate:
    preference: ServingPreference
    previous: _PreferenceBinding | None
    provider_project_id: str | None = field(repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class ServingOwner:
    """Identity of one issued grant, without retaining its credentials."""

    provider_key: str
    account_key: str
    last_refresh: datetime
    generation: bytes
    provider_project_id: str | None = field(default=None, repr=False)
    identity_subject: str | None = field(default=None, repr=False)

    @classmethod
    def from_grant(
        cls,
        provider: str,
        account: str,
        refreshed: datetime,
        encrypted_access: bytes,
        provider_project_id: str | None = None,
        *,
        identity_subject: str | None = None,
    ) -> ServingOwner:
        subject = identity_subject if provider == ProviderKey.GEMINI.value else None
        return cls(provider, account, refreshed, sha256(encrypted_access).digest(), provider_project_id, subject)

    @classmethod
    def from_lease(cls, lease: ServingLease) -> ServingOwner:
        return cls.from_grant(
            lease.provider_key,
            lease.account_key,
            lease.expected_last_refresh,
            lease.expected_access_token_encrypted,
            lease.provider_project_id,
            identity_subject=lease.expected_identity_subject,
        )

    def matches(
        self,
        provider: str,
        account: str,
        refreshed: datetime,
        encrypted_access: bytes,
        provider_project_id: str | None = None,
        *,
        identity_subject: str | None = None,
    ) -> bool:
        return (
            self.provider_key == provider
            and self.account_key == account
            and self.last_refresh == refreshed
            and self.provider_project_id == provider_project_id
            and (provider != ProviderKey.GEMINI.value or self.identity_subject == identity_subject)
            and self.generation == sha256(encrypted_access).digest()
        )


@dataclass(frozen=True, slots=True)
class ServingSelection:
    upstream_model: str | None = None
    exclusive: bool = False
    preference: ServingPreference | None = field(default=None, repr=False)
    required_owner: ServingOwner | None = field(default=None, repr=False)
    allowed_account_keys: frozenset[str] | None = field(default=None, repr=False)
    provider_project_id: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ServingRoute:
    account_ref: str | None
    reason: Literal["rotation", "preferred", "preferred_busy", "preferred_unavailable", "owner"]


@dataclass(frozen=True, slots=True)
class ServingLease:
    """One acquired account with its decrypted credentials, for one upstream use.

    The credential and compare-and-set guard fields are excluded from the
    dataclass repr on purpose: `str(lease)` and `repr(lease)` -- and therefore
    any log line or f-string -- render identity only. The guard fields carry
    the original credential generation, project and, for Gemini, Google subject.
    A stale lease cannot overwrite a reimport, owner change or operator pause.
    """

    provider_key: str
    account_key: str
    credentials: ProviderAccountCredentials = field(repr=False)
    expected_access_token_encrypted: bytes = field(repr=False)
    expected_last_refresh: datetime = field(repr=False)
    access_expires_at: datetime | None = field(default=None, repr=False)
    provider_project_id: str | None = field(default=None, repr=False)
    expected_identity_subject: str | None = field(default=None, repr=False, kw_only=True)
    _claim: object | None = field(default=None, repr=False, compare=False)
    _confirmed_model: str | None = field(default=None, repr=False, compare=False)
    _preference_update: _PreferenceUpdate | None = field(default=None, repr=False, compare=False)
    route: ServingRoute | None = field(default=None, repr=False, compare=False)

    @property
    def identity(self) -> tuple[str, str]:
        """Opaque (provider key, account key) pair this lease was acquired for."""

        return (self.provider_key, self.account_key)


class ProviderServingPool:
    """Replica-local selection and failure health over ACTIVE provider accounts.

    The pool reads the store through `ProviderAccountRepository` and keeps its
    rotation and cooldown tables in memory, so every instance is one replica's
    view: two replicas share nothing, cooldowns never reach the database, and
    account rows keep carrying durable lifecycle state only. A required owner
    restricts eligibility to its original grant. A soft preference ranks a
    prior successful account first among eligible free candidates. Otherwise
    select the least recently served, breaking ties by identity.
    Disconnects and idle ends release a claim without renewing a preference.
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
        self._project_cooldowns: OrderedDict[tuple[str, str], _ProjectCooldown] = OrderedDict()
        self._claims: dict[tuple[str, str], object] = {}
        self._preferences: OrderedDict[tuple[str, str | None, bytes], _PreferenceBinding] = OrderedDict()

    def _preference_for(self, provider: str, selection: ServingSelection, now: float) -> _PreferenceUpdate | None:
        preference = selection.preference
        if not selection.exclusive or preference is None or not preference.key or preference.max_age_seconds <= 0:
            return None
        key = (provider, selection.provider_project_id, preference.key)
        previous = self._preferences.get(key)
        if previous is not None and now - previous.last_success >= min(
            previous.max_age_seconds, preference.max_age_seconds
        ):
            del self._preferences[key]
            previous = None
        return _PreferenceUpdate(preference, previous, selection.provider_project_id)

    def _remember_success(self, lease: ServingLease) -> None:
        update = lease._preference_update
        if update is None:
            return
        key = (lease.provider_key, update.provider_project_id, update.preference.key)
        # A concurrent turn may have established a newer binding during this attempt.
        if self._preferences.get(key) is not update.previous:
            return
        self._preferences[key] = _PreferenceBinding(
            lease.account_key, self._clock.monotonic(), update.preference.max_age_seconds
        )
        self._preferences.move_to_end(key)
        if len(self._preferences) > _MAX_SERVING_PREFERENCES:
            self._preferences.popitem(last=False)

    def _provider_value(self, provider: ProviderDescriptor | ProviderKey | str) -> str:
        """Resolve a descriptor, enum member or raw key onto its registry-validated value."""

        key = provider.key if isinstance(provider, ProviderDescriptor) else provider
        return self._registry.get(key).key.value

    async def acquire(
        self,
        provider: ProviderDescriptor | ProviderKey | str,
        *,
        selection: ServingSelection = ServingSelection(),
    ) -> ServingLease | None:
        """Return a free lease, None for no eligible account, or raise ServingAccountsBusy.

        Finish all database awaits before claiming a slot. The synchronous
        selection and handoff cannot race another task or leak an unreturned
        claim if the session's asynchronous cleanup is interrupted.
        """
        provider_value = self._provider_value(provider)
        if selection.provider_project_id is not None and not selection.provider_project_id.strip():
            return None
        async with self._session_factory() as session:
            repo = ProviderAccountRepository(session, self._encryptor, registry=self._registry)
            candidates = (
                await repo.list(provider_value)
                if selection.upstream_model is None
                else await repo.list_for_model(
                    provider_value, selection.upstream_model, now=to_utc_naive(self._clock.now())
                )
            )
            session.expunge_all()

        now = self._clock.monotonic()
        expires_after = to_utc_naive(self._clock.now()) if selection.exclusive else None
        owner = selection.required_owner
        eligible = [
            row
            for row in candidates
            if (
                owner is None
                or owner.matches(
                    provider_value,
                    row.account_key,
                    row.last_refresh,
                    row.access_token_encrypted,
                    row.provider_project_id,
                    identity_subject=row.identity_subject,
                )
            )
            and (selection.provider_project_id is None or selection.provider_project_id == row.provider_project_id)
            and (selection.allowed_account_keys is None or row.account_key in selection.allowed_account_keys)
            and repo.to_snapshot(row).state is ProviderAccountState.ACTIVE
            and self._cooldown_until.get((provider_value, row.account_key), _NEVER_COOLED) <= now
            and self._project_until(_gemini_scope(provider_value, row.provider_project_id, selection.upstream_model))
            <= now
            and (expires_after is None or row.access_expires_at is None or row.access_expires_at > expires_after)
        ]
        if not eligible:
            return None
        update = self._preference_for(provider_value, selection, now)
        preferred = update.previous.account_key if update is not None and update.previous is not None else None
        preferred_busy = (
            preferred is not None
            and (provider_value, preferred) in self._claims
            and any(candidate.account_key == preferred for candidate in eligible)
        )
        if preferred_busy:
            # A temporary spillover cannot move the conversation, even if it finishes first.
            update = None
        free = (row for row in eligible if (provider_value, row.account_key) not in self._claims)
        row = min(
            free,
            key=lambda candidate: (
                candidate.account_key != preferred,
                self._last_served.get((provider_value, candidate.account_key), _NEVER_SELECTED),
                candidate.account_key,
            ),
            default=None,
        )
        if row is None:
            raise ServingAccountsBusy()
        self._selection_ordinal += 1
        self._last_served[(provider_value, row.account_key)] = (now, self._selection_ordinal)
        try:
            credentials = repo.decrypt_credentials(row)
        except InvalidToken:
            raise AccountProviderError(
                f"provider {provider_value!r} account {row.account_key!r} credentials cannot be decrypted for serving"
            ) from None
        route = None
        if provider_value in {ProviderKey.GROK.value, ProviderKey.CURSOR.value, ProviderKey.GEMINI.value}:
            if owner is not None:
                route = ServingRoute(row.request_log_ref, "owner")
            elif preferred is None:
                route = ServingRoute(row.request_log_ref, "rotation")
            elif preferred == row.account_key:
                route = ServingRoute(row.request_log_ref, "preferred")
            else:
                route = ServingRoute(
                    row.request_log_ref, "preferred_busy" if preferred_busy else "preferred_unavailable"
                )
        lease = ServingLease(
            route=route,
            provider_key=provider_value,
            account_key=row.account_key,
            credentials=credentials,
            expected_access_token_encrypted=row.access_token_encrypted,
            expected_last_refresh=row.last_refresh,
            access_expires_at=row.access_expires_at,
            provider_project_id=row.provider_project_id,
            expected_identity_subject=row.identity_subject if provider_value == ProviderKey.GEMINI.value else None,
            _claim=object() if selection.exclusive else None,
            _confirmed_model=selection.upstream_model,
            _preference_update=update,
        )
        if lease._claim is not None:
            self._claims[lease.identity] = lease._claim
        return lease

    async def lease_is_current(self, lease: ServingLease) -> bool:
        """Recheck the original eligibility in a fresh transaction after waiting for egress."""
        if self._claims.get(lease.identity) is not lease._claim:
            return False
        async with self._session_factory() as session:
            repo = ProviderAccountRepository(session, self._encryptor, registry=self._registry)
            current = await repo.serving_grant_is_current(
                lease.provider_key,
                lease.account_key,
                expected_access_token_encrypted=lease.expected_access_token_encrypted,
                expected_last_refresh=lease.expected_last_refresh,
                expected_provider_project_id=lease.provider_project_id,
                expected_identity_subject=lease.expected_identity_subject,
                upstream_model=lease._confirmed_model,
                now=to_utc_naive(self._clock.now()),
            )
        return (
            current
            and self._claims.get(lease.identity) is lease._claim
            and self._cooldown_until.get(lease.identity, _NEVER_COOLED) <= self._clock.monotonic()
            and (lease.access_expires_at is None or lease.access_expires_at > to_utc_naive(self._clock.now()))
        )

    def _finish_claim(self, lease: ServingLease) -> bool:
        if self._claims.get(lease.identity) is not lease._claim:
            return False
        if lease._claim is not None:
            del self._claims[lease.identity]
        return True

    async def persist_rotation(
        self,
        lease: ServingLease,
        *,
        access_token: str,
        refresh_token: str | None,
        access_expires_at: datetime,
    ) -> ServingLease | None:
        """Commit a successful refresh, without changing selection or health."""

        if self._claims.get(lease.identity) is not lease._claim:
            return None
        expires_at = to_utc_naive(access_expires_at)
        async with self._session_factory() as session:
            repo = ProviderAccountRepository(session, self._encryptor, registry=self._registry)
            generation = await repo.rotate_credentials_if_unchanged(
                lease.provider_key,
                lease.account_key,
                expected_access_token_encrypted=lease.expected_access_token_encrypted,
                expected_last_refresh=lease.expected_last_refresh,
                expected_provider_project_id=lease.provider_project_id,
                expected_identity_subject=lease.expected_identity_subject,
                access_token=access_token,
                refresh_token=refresh_token,
                access_expires_at=expires_at,
            )
        if generation is None or self._claims.get(lease.identity) is not lease._claim:
            return None
        encrypted_access, refreshed_at = generation
        replacement = ServingLease(
            route=lease.route,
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
            expected_identity_subject=lease.expected_identity_subject,
            _claim=object() if lease._claim is not None else None,
            _confirmed_model=lease._confirmed_model,
            _preference_update=lease._preference_update,
        )
        if replacement._claim is not None:
            self._claims[replacement.identity] = replacement._claim
        return replacement

    def report_success(self, lease: ServingLease) -> None:
        """Credit only the current owner and remember eligible successful routes."""

        if self._finish_claim(lease):
            self._failure_streaks.pop(lease.identity, None)
            self._cooldown_until.pop(lease.identity, None)
            scope = _gemini_scope(lease.provider_key, lease.provider_project_id, lease._confirmed_model)
            if scope is not None and self._project_until(scope) <= self._clock.monotonic():
                self._project_cooldowns.pop(scope, None)
            self._remember_success(lease)

    def _project_until(self, scope: tuple[str, str] | None) -> float:
        cooldown = self._project_cooldowns.get(scope) if scope is not None else None
        return cooldown.until if cooldown is not None else _NEVER_COOLED

    def project_cooldown_remaining(self, project: str, model: str) -> timedelta:
        """Remaining Gemini pause for this project and native model on this replica."""
        remaining = self._project_until((project, model)) - self._clock.monotonic()
        return timedelta(seconds=max(0.0, remaining))

    def _failure_delay(self, kind: ServingFailureKind, streak: int, retry_after_seconds: int | None) -> timedelta:
        try:
            seconds = (
                self._base_cooldown.total_seconds() * _FAILURE_COOLDOWN_WEIGHTS[kind] * self._backoff ** (streak - 1)
            )
        except OverflowError:
            return self._max_cooldown
        seconds = max(seconds, retry_after_seconds or 0)
        if seconds >= self._max_cooldown.total_seconds():
            return self._max_cooldown
        return timedelta(seconds=seconds)

    def report_failure(
        self, lease: ServingLease, kind: ServingFailureKind, *, retry_after_seconds: int | None = None
    ) -> timedelta:
        """Cool the current owner's account or the shared Gemini quota scope."""
        if not self._finish_claim(lease):
            return timedelta(0)
        now = self._clock.monotonic()
        scope = _gemini_scope(lease.provider_key, lease.provider_project_id, lease._confirmed_model)
        if scope is not None and kind in (ServingFailureKind.RATE_LIMITED, ServingFailureKind.QUOTA_EXHAUSTED):
            previous = self._project_cooldowns.get(scope)
            streak = previous.streak + 1 if previous is not None else 1
            delay = self._failure_delay(kind, streak, retry_after_seconds)
            until = max(self._project_until(scope), now + delay.total_seconds())
            self._project_cooldowns[scope] = _ProjectCooldown(until, streak)
            self._project_cooldowns.move_to_end(scope)
            # Keep active pauses even when the history exceeds its target size.
            if len(self._project_cooldowns) > _MAX_PROJECT_HISTORY:
                for key in list(self._project_cooldowns):
                    if self._project_cooldowns[key].until <= now:
                        del self._project_cooldowns[key]
                        if len(self._project_cooldowns) <= _MAX_PROJECT_HISTORY:
                            break
            return delay

        identity = lease.identity
        streak = self._failure_streaks.get(identity, 0) + 1
        self._failure_streaks[identity] = streak
        delay = self._failure_delay(kind, streak, retry_after_seconds)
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

        self._finish_claim(lease)

    async def report_auth_rejected(self, lease: ServingLease) -> bool:
        """Move the lease's account ACTIVE -> REAUTH_REQUIRED when nothing moved first.

        The write is the repository's conditional transition: it applies only
        when the stored row is still ACTIVE and still carries the credential
        ciphertext, project, Gemini subject and last-refresh captured at acquire
        time, so a fresher reimport or an operator pause wins and the stale report is dropped.
        Returns whether the transition applied; `False` is not an error and
        never penalizes the account on this replica.
        """

        if self._claims.get(lease.identity) is not lease._claim:
            return False
        try:
            async with self._session_factory() as session:
                repo = ProviderAccountRepository(session, self._encryptor, registry=self._registry)
                applied = await repo.mark_reauth_required_if_unchanged(
                    lease.provider_key,
                    lease.account_key,
                    expected_access_token_encrypted=lease.expected_access_token_encrypted,
                    expected_last_refresh=lease.expected_last_refresh,
                    expected_provider_project_id=lease.provider_project_id,
                    expected_identity_subject=lease.expected_identity_subject,
                )
            if applied:
                self._cooldown_until.pop(lease.identity, None)
                self._failure_streaks.pop(lease.identity, None)
            return applied
        finally:
            self._finish_claim(lease)
