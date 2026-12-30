"""Onboarding of upstream provider accounts into the durable account store.

The service seam between an operator-facing import (a later dashboard flow,
CLI import, or a provider's own auth client) and the existing immutable
domain plus `ProviderAccountRepository`: one call takes a provider key, an
opaque account key, optional identity metadata and credential values, and
lands exactly one store row whose lifecycle state is resolved through the
declared transition graph.

The lifecycle outcome is deliberate per stored state, with the declared
graph (`app.modules.account_providers.states`) as the only enforcer:

- a first import lands `active`;
- an `active` or `paused` record keeps its stored state -- token freshness
  never silently resumes an operator pause;
- a `reauth_required` record moves to `active` along its declared
  transition, because a reimport with working credentials is exactly how
  the reauth demand is satisfied;
- `banned` and `retired` refuse the import before anything is written: the
  declared graph has no move from either state back toward serving, so
  `transition_account_state` raises and the stored row stays untouched.

Reimports are idempotent by identity: onboarding the same (provider key,
account key) pair again updates that one row in place and reports that no
new record was created. Duplicate identity is defined per provider: at most
one account key may carry a given provider-side `identity_subject`; a
second claim is refused with an error naming only the provider key and the
conflicting account keys, while the same subject under a different provider
stays two independent records.

Plaintext discipline: credential values exist only in memory -- on the
request payload, whose token fields are excluded from `repr`, and as
repository arguments that the repository encrypts. Nothing in this module
logs, and no result, snapshot, or error carries a credential value;
persistence stays ciphertext-only inside the repository.

The default operation commits one import. A caller composing an atomic
import with other writes owns the transaction when passing commit=False.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from re import fullmatch
from typing import Final

from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.descriptors import ProviderDescriptor, ProviderKey
from app.modules.account_providers.errors import (
    AccountProviderError,
    InvalidAccountIdentityError,
)
from app.modules.account_providers.registry import DEFAULT_REGISTRY, ProviderRegistry
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.states import ProviderAccountState, transition_account_state
from app.modules.dashboard_users.repository import normalize_email

GEMINI_ACCOUNT_PREFIX = "gemini-api-"


def is_gemini_enrollment_key(key: str) -> bool:
    return fullmatch(GEMINI_ACCOUNT_PREFIX + r"[a-f0-9]{32}", key) is not None


async def gemini_manual_conflict(repository: ProviderAccountRepository, account_key: str, email: str | None) -> bool:
    if is_gemini_enrollment_key(account_key):
        return True
    rows = await repository.lock_accounts_for_import(ProviderKey.GEMINI)
    hint = normalize_email(email)
    return hint is not None and any(
        is_gemini_enrollment_key(row.account_key) and normalize_email(row.email) == hint for row in rows
    )


class ProviderAccountOnboardingError(AccountProviderError):
    """Base class for onboarding errors; messages never carry credential values."""


class IncompleteProviderAccountCredentialsError(ProviderAccountOnboardingError):
    """Raised when an import omits a required credential value or sends an empty one.

    The error names only the provider key and the missing credential's role,
    never the rejected value.
    """

    def __init__(self, provider_key: str, role: str) -> None:
        self.provider_key = provider_key
        self.role = role
        super().__init__(f"provider {provider_key!r} account import requires a non-empty {role}")


class DuplicateProviderAccountIdentityError(ProviderAccountOnboardingError):
    """Raised when a second account key claims a subject already onboarded on the provider."""

    def __init__(self, provider_key: str, account_key: str, existing_account_key: str) -> None:
        self.provider_key = provider_key
        self.account_key = account_key
        self.existing_account_key = existing_account_key
        super().__init__(
            f"provider {provider_key!r} identity subject is already onboarded as account key "
            f"{existing_account_key!r}; refusing import under {account_key!r}"
        )


def _key_value(provider_key: str | ProviderKey) -> str:
    return provider_key.value if isinstance(provider_key, ProviderKey) else provider_key


@dataclass(frozen=True, slots=True)
class ProviderAccountImport:
    """One provider-account onboarding request.

    Identity is the (provider key, opaque account key) pair the domain and
    store scope everything to. `identity_subject` is the optional
    provider-side subject the account authenticates as, unique per provider
    when present; `email` and `display_name` are descriptive metadata. The
    account key is never a credential, and token values exist only in
    memory: their fields are excluded from `repr`, they are never logged,
    and they reach persistence only as repository arguments that the
    repository encrypts.

    The refresh token follows the provider's typed credential profile: the
    provider descriptor (`refresh_required`) decides whether an
    absent refresh token is an incomplete import, so profile-optional
    providers (Cursor, GitHub Copilot) import without one. Construction
    alone already refuses a present-but-blank refresh token for every
    provider -- no empty string ever reaches the store -- while the
    absent-vs-required verdict is the onboarding service's, which resolves
    the provider descriptor through the registry.
    """

    provider_key: str | ProviderKey
    account_key: str
    access_token: str = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    id_token: str | None = field(default=None, repr=False)
    email: str | None = None
    display_name: str | None = None
    identity_subject: str | None = None
    access_expires_at: datetime | None = None
    provider_project_id: str | None = None
    owner_user_id: str | None = None

    def __post_init__(self) -> None:
        if not self.account_key:
            raise InvalidAccountIdentityError(_key_value(self.provider_key))
        if not self.access_token.strip():
            raise IncompleteProviderAccountCredentialsError(_key_value(self.provider_key), "access token")
        if self.refresh_token is not None and not self.refresh_token.strip():
            raise IncompleteProviderAccountCredentialsError(_key_value(self.provider_key), "refresh token")
        if self.id_token is not None and not self.id_token.strip():
            raise IncompleteProviderAccountCredentialsError(_key_value(self.provider_key), "id token")


@dataclass(frozen=True, slots=True)
class OnboardedProviderAccountMetadata:
    email: str | None
    display_name: str | None
    identity_subject: str | None
    last_refresh: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class OnboardedProviderAccount:
    """Outcome of one onboarding call, in domain terms.

    Carries the mapped snapshot, what the import did (`created`), the
    lifecycle state the record had before the import (`None` when it inserted
    the record), and non-secret stored metadata for the API response. It never
    carries plaintext or ciphertext credentials.
    """

    snapshot: ProviderAccountSnapshot
    created: bool
    previous_state: ProviderAccountState | None
    metadata: OnboardedProviderAccountMetadata


# Stored states a reimport never moves: `active` is already serving, and a
# `paused` record stays paused because resuming is an explicit operator
# decision, not a side effect of fresh credentials.
_KEEP_STORED_STATE: Final[frozenset[ProviderAccountState]] = frozenset(
    {ProviderAccountState.ACTIVE, ProviderAccountState.PAUSED}
)


def _resolve_onboarded_state(current: ProviderAccountState | None) -> ProviderAccountState:
    """Resolve the lifecycle state an import lands on, through the declared graph.

    A first import (`current is None`) lands `active`. Every other outcome is
    the declared graph's verdict on "fresh credentials arrived": the
    `reauth_required -> active` recovery is declared and taken, kept states
    return unchanged, and `banned`/`retired` have no declared move toward
    serving, so the transition function raises before any write happens.
    """

    if current is None:
        return ProviderAccountState.ACTIVE
    if current is ProviderAccountState.REAUTH_REQUIRED or current not in _KEEP_STORED_STATE:
        return transition_account_state(current, ProviderAccountState.ACTIVE)
    return current


class ProviderAccountOnboardingService:
    """Idempotent, lifecycle-aware importer into the provider account store.

    Wraps one `ProviderAccountRepository` (and the same registry it
    validates against) at a single write seam; reads, deletion, and
    credential decryption stay on the repository.
    """

    def __init__(
        self,
        repository: ProviderAccountRepository,
        *,
        registry: ProviderRegistry = DEFAULT_REGISTRY,
    ) -> None:
        self._repository = repository
        self._registry = registry

    async def onboard_account(self, request: ProviderAccountImport, *, commit: bool = True) -> OnboardedProviderAccount:
        """Validate and persist one provider account import, idempotently.

        Resolves the provider through the registry, refuses a duplicate
        identity subject on the same provider, resolves the lifecycle state
        through the declared graph (a banned or retired record refuses the
        import with no write), then upserts exactly one record for the
        (provider, account key) identity and maps it back onto the domain
        snapshot.
        """

        descriptor: ProviderDescriptor = self._registry.get(request.provider_key)
        if descriptor.refresh_required and request.refresh_token is None:
            raise IncompleteProviderAccountCredentialsError(descriptor.key.value, "refresh token")
        await self._reject_duplicate_identity(descriptor, request)
        existing = await self._repository.get(descriptor.key, request.account_key)
        previous_state = None if existing is None else self._repository.to_snapshot(existing).state
        snapshot = ProviderAccountSnapshot(
            provider=descriptor,
            account_key=request.account_key,
            state=_resolve_onboarded_state(previous_state),
        )
        row = await self._repository.upsert(
            snapshot,
            access_token=request.access_token,
            refresh_token=request.refresh_token,
            id_token=request.id_token,
            email=request.email,
            display_name=request.display_name,
            identity_subject=request.identity_subject,
            access_expires_at=request.access_expires_at,
            provider_project_id=request.provider_project_id,
            owner_user_id=request.owner_user_id,
            commit=commit,
        )
        return OnboardedProviderAccount(
            snapshot=self._repository.to_snapshot(row),
            created=existing is None,
            previous_state=previous_state,
            metadata=OnboardedProviderAccountMetadata(
                email=row.email,
                display_name=row.display_name,
                identity_subject=row.identity_subject,
                last_refresh=row.last_refresh,
                created_at=row.created_at,
                updated_at=row.updated_at,
            ),
        )

    async def _reject_duplicate_identity(self, descriptor: ProviderDescriptor, request: ProviderAccountImport) -> None:
        """Refuse a subject a different account key already carries on this provider."""

        if request.identity_subject is None:
            return
        provider_value = descriptor.key.value
        for row in await self._repository.list(provider_value):
            if row.identity_subject == request.identity_subject and row.account_key != request.account_key:
                raise DuplicateProviderAccountIdentityError(provider_value, request.account_key, row.account_key)
