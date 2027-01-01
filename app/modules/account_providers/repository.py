"""Persistence for provider accounts: encrypted credentials plus durable lifecycle rows.

Store-only seam between the immutable account-provider domain and the
database: one row per (provider key, opaque account key), credentials stored
only as `TokenEncryptor` ciphertext, lifecycle state stored as declared
`ProviderAccountState` values and mapped back onto the domain enum on every
read. Serving can restrict its candidates to current grants with matching
model observations; the caller owns selection and cooldowns.

Model inventory writes share this transaction through catalog_repository.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import cast
from uuid import uuid4

from sqlalchemy import Select, delete, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import TokenEncryptor
from app.core.utils.time import to_utc_naive, utcnow
from app.db.models import ProviderAccount, ProviderAccountModelCapability, ProviderAccountModelSync
from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.catalog_repository import grant_subject_matches, invalidate_project_inventory
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.errors import AccountProviderError
from app.modules.account_providers.registry import DEFAULT_REGISTRY, ProviderRegistry
from app.modules.account_providers.states import ProviderAccountState, transition_account_state

_PRESERVE_OWNER = object()


@dataclass(frozen=True, slots=True)
class ProviderAccountCredentials:
    """Decrypted credentials of one stored account.

    Plaintext exists only inside this value object, in memory: it is never
    persisted, never logged and never carried by an ORM row or an error.
    The refresh token is `None` exactly when the stored row carries a NULL
    refresh column -- the typed credential profile of profile-optional
    providers (see `ProviderDescriptor.refresh_required`).
    """

    access_token: str
    refresh_token: str | None
    id_token: str | None


@dataclass(frozen=True, slots=True)
class ProviderAccountStateChange:
    """Outcome of one state-only lifecycle write, in domain terms.

    Carries the declared lifecycle states the request moved between and
    whether a write happened. An idempotent same-state request reports
    `changed=False` with equal states. No credential, metadata, or
    timestamp fact is included, so the value is safe to render and log.
    """

    current: ProviderAccountState
    target: ProviderAccountState
    changed: bool


def _active_serving_accounts(provider_key: str, now: datetime) -> Select[ProviderAccount]:
    return select(ProviderAccount).where(
        ProviderAccount.provider_key == provider_key,
        ProviderAccount.state == ProviderAccountState.ACTIVE.value,
        or_(ProviderAccount.access_expires_at.is_(None), ProviderAccount.access_expires_at > now),
    )


def _confirmed_model_accounts(provider_key: str, now: datetime) -> Select[ProviderAccount]:
    return (
        _active_serving_accounts(provider_key, now)
        .join(ProviderAccountModelSync)
        .join_from(ProviderAccount, ProviderAccountModelCapability)
        .where(
            ProviderAccountModelSync.grant_refreshed_at == ProviderAccount.last_refresh,
            ProviderAccountModelSync.last_success_at.is_not(None),
        )
    )


async def confirmed_provider_models(
    session: AsyncSession,
    provider_key: ProviderKey,
    *,
    allowed_account_keys: set[str] | None = None,
    provider_project_id: str | None = None,
    now: datetime | None = None,
) -> set[str]:
    stmt = (
        _confirmed_model_accounts(provider_key.value, now if now is not None else utcnow())
        .with_only_columns(ProviderAccountModelCapability.upstream_model, maintain_column_froms=True)
        .distinct()
    )
    if provider_project_id is not None:
        if not provider_project_id.strip():
            return set()
        stmt = stmt.where(ProviderAccount.provider_project_id == provider_project_id)
    if allowed_account_keys is not None:
        stmt = stmt.where(ProviderAccount.account_key.in_(allowed_account_keys))
    return set(await session.scalars(stmt))


class ProviderAccountRepository:
    """Upsert/get/list/delete over provider account rows, domain-mapped.

    Writes take a `ProviderAccountSnapshot`, so only declared providers and
    declared lifecycle states can enter the store, and tokens are encrypted at
    this single write path. Reads fail closed: a row whose stored state no
    longer maps onto the declared lifecycle raises a safe
    `AccountProviderError` naming only the provider key and the state value.
    """

    def __init__(
        self,
        session: AsyncSession,
        encryptor: TokenEncryptor,
        *,
        registry: ProviderRegistry = DEFAULT_REGISTRY,
    ) -> None:
        self._session = session
        self._encryptor = encryptor
        self._registry = registry

    @asynccontextmanager
    async def import_transaction(self) -> AsyncGenerator[AsyncSession]:
        try:
            yield self._session
            await self._session.commit()
        except BaseException:
            await self._session.rollback()
            raise

    async def upsert(
        self,
        snapshot: ProviderAccountSnapshot,
        *,
        access_token: str,
        refresh_token: str | None = None,
        id_token: str | None = None,
        email: str | None = None,
        display_name: str | None = None,
        identity_subject: str | None = None,
        last_refresh: datetime | None = None,
        access_expires_at: datetime | None = None,
        provider_project_id: str | None = None,
        owner_user_id: str | None | object = _PRESERVE_OWNER,
        commit: bool = True,
    ) -> ProviderAccount:
        """Insert or fully replace the store row for `snapshot`'s identity.

        The identity pair is (provider key, account key); a second upsert for
        the same pair replaces credentials, metadata and lifecycle state in
        place and never creates a second row.

        The refresh token is optional exactly when the provider descriptor
        declares the optional refresh-token credential profile: an omitted
        value stores a NULL column (never an empty ciphertext). A provider
        whose profile requires a refresh token refuses an omitted value
        before any write, so required-profile rows always carry ciphertext.
        """

        descriptor = self._registry.get(snapshot.provider.key)
        if descriptor.refresh_required and refresh_token is None:
            raise AccountProviderError(f"provider {descriptor.key.value!r} requires a non-empty refresh token")
        provider_key = descriptor.key.value
        encrypted_access = self._encryptor.encrypt(access_token)
        encrypted_refresh = None if refresh_token is None else self._encryptor.encrypt(refresh_token)
        encrypted_id = None if id_token is None else self._encryptor.encrypt(id_token)
        refreshed_at = last_refresh if last_refresh is not None else utcnow()

        row = await self._session.get(
            ProviderAccount, (provider_key, snapshot.account_key), populate_existing=True, with_for_update=True
        )
        retire_inventory = row is not None and (
            row.provider_project_id != provider_project_id or descriptor.key == ProviderKey.GEMINI
        )
        if row is None:
            row = ProviderAccount(
                provider_key=provider_key,
                account_key=snapshot.account_key,
                email=email,
                display_name=display_name,
                identity_subject=identity_subject,
                state=snapshot.state.value,
                access_token_encrypted=encrypted_access,
                refresh_token_encrypted=encrypted_refresh,
                id_token_encrypted=encrypted_id,
                last_refresh=refreshed_at,
                access_expires_at=access_expires_at,
                provider_project_id=provider_project_id,
                owner_user_id=None if owner_user_id is _PRESERVE_OWNER else cast("str | None", owner_user_id),
            )
            self._session.add(row)
        else:
            if (
                descriptor.key in (ProviderKey.GROK, ProviderKey.CURSOR, ProviderKey.GEMINI)
                and row.request_log_ref is None
            ):
                row.request_log_ref = uuid4().hex
            row.email = email
            row.display_name = display_name
            row.identity_subject = identity_subject
            row.state = snapshot.state.value
            row.access_token_encrypted = encrypted_access
            row.refresh_token_encrypted = encrypted_refresh
            row.id_token_encrypted = encrypted_id
            row.last_refresh = refreshed_at
            row.access_expires_at = access_expires_at
            row.provider_project_id = provider_project_id
            if owner_user_id is not _PRESERVE_OWNER:
                row.owner_user_id = cast("str | None", owner_user_id)
        await self._session.flush()
        if retire_inventory:
            await invalidate_project_inventory(self._session, provider_key, snapshot.account_key)
        await self._session.refresh(row)
        self._session.expunge(row)
        if commit:
            await self._session.commit()
        return row

    async def get(self, provider_key: ProviderKey | str, account_key: str) -> ProviderAccount | None:
        """The stored row for one (provider, account) identity, or `None`.

        Raises `UnknownProviderError` for a provider outside the registry and
        a safe `AccountProviderError` when the stored state is undeclared.
        """

        row = await self._session.get(ProviderAccount, (self._resolve_provider_key(provider_key), account_key))
        if row is not None:
            self._declared_state(row)
        return row

    async def get_for_owner(
        self,
        provider_key: ProviderKey | str,
        account_key: str,
        owner_user_id: str,
    ) -> ProviderAccount | None:
        row = await self._session.scalar(
            select(ProviderAccount).where(
                ProviderAccount.provider_key == self._resolve_provider_key(provider_key),
                ProviderAccount.account_key == account_key,
                ProviderAccount.owner_user_id == owner_user_id,
            )
        )
        if row is not None:
            self._declared_state(row)
        return row

    async def list(self, provider_key: ProviderKey | str | None = None) -> Sequence[ProviderAccount]:
        """Stored rows ordered by identity, optionally one provider's only."""

        stmt = select(ProviderAccount).order_by(ProviderAccount.provider_key.asc(), ProviderAccount.account_key.asc())
        if provider_key is not None:
            stmt = stmt.where(ProviderAccount.provider_key == self._resolve_provider_key(provider_key))
        rows = (await self._session.execute(stmt)).scalars().all()
        for row in rows:
            self._declared_state(row)
        return rows

    async def lock_accounts_for_import(self, provider: ProviderKey) -> Sequence[ProviderAccount]:
        """Serialize owner and alias checks, including identities with no row yet."""
        if self._session.get_bind().dialect.name == "sqlite":
            await self._session.execute(text("UPDATE provider_accounts SET state = state WHERE 1 = 0"))
        else:
            await self._session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:scope))"), {"scope": f"metis:{provider.value}:import"}
            )
        stmt = (
            select(ProviderAccount)
            .where(ProviderAccount.provider_key == provider.value)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(stmt)).all()

    async def list_for_model(
        self, provider_key: ProviderKey | str, upstream_model: str, *, now: datetime | None = None
    ) -> Sequence[ProviderAccount]:
        """Only use a confirmed upstream model on the same live grant that observed it."""
        stmt = _confirmed_model_accounts(
            self._resolve_provider_key(provider_key), now if now is not None else utcnow()
        ).where(ProviderAccountModelCapability.upstream_model == upstream_model)
        return (await self._session.scalars(stmt)).all()

    async def serving_grant_is_current(
        self,
        provider_key: ProviderKey | str,
        account_key: str,
        *,
        expected_access_token_encrypted: bytes,
        expected_last_refresh: datetime,
        expected_provider_project_id: str | None,
        expected_identity_subject: str | None = None,
        upstream_model: str | None,
        now: datetime,
    ) -> bool:
        """Verify the selected generation and optional model without reloading credentials."""
        provider = self._resolve_provider_key(provider_key)
        if upstream_model is None:
            stmt = _active_serving_accounts(provider, now)
        else:
            stmt = _confirmed_model_accounts(provider, now).where(
                ProviderAccountModelCapability.upstream_model == upstream_model
            )
        stmt = stmt.where(
            ProviderAccount.account_key == account_key,
            ProviderAccount.last_refresh == expected_last_refresh,
            ProviderAccount.access_token_encrypted == expected_access_token_encrypted,
            ProviderAccount.provider_project_id == expected_provider_project_id,
            grant_subject_matches(provider, expected_identity_subject),
        )
        lookup = stmt.with_only_columns(ProviderAccount.account_key, maintain_column_froms=True)
        return await self._session.scalar(lookup) is not None

    async def delete(self, provider_key: ProviderKey | str, account_key: str) -> bool:
        """Remove exactly the (provider, account) row; `True` when it existed."""

        provider_value = self._resolve_provider_key(provider_key)
        deleted = await self._session.execute(
            delete(ProviderAccount)
            .where(ProviderAccount.provider_key == provider_value)
            .where(ProviderAccount.account_key == account_key)
            .returning(ProviderAccount.account_key)
            .execution_options(synchronize_session=False)
        )
        if deleted.scalar_one_or_none() is None:
            await self._session.rollback()
            return False
        await self._session.commit()
        return True

    async def mark_reauth_required_if_unchanged(
        self,
        provider_key: ProviderKey | str,
        account_key: str,
        *,
        expected_access_token_encrypted: bytes,
        expected_last_refresh: datetime | None = None,
        expected_provider_project_id: str | None = None,
        expected_identity_subject: str | None = None,
    ) -> bool:
        """Require sign-in only on the original active grant, project and Gemini subject."""

        provider_value = self._resolve_provider_key(provider_key)
        stmt = (
            update(ProviderAccount)
            .where(ProviderAccount.provider_key == provider_value)
            .where(ProviderAccount.account_key == account_key)
            .where(ProviderAccount.state == ProviderAccountState.ACTIVE.value)
            .where(ProviderAccount.provider_project_id == expected_provider_project_id)
            .where(grant_subject_matches(provider_value, expected_identity_subject))
            .where(ProviderAccount.access_token_encrypted == expected_access_token_encrypted)
        )
        if expected_last_refresh is not None:
            stmt = stmt.where(ProviderAccount.last_refresh == expected_last_refresh)
        result = await self._session.execute(
            stmt.values(state=ProviderAccountState.REAUTH_REQUIRED.value)
            .returning(ProviderAccount.account_key)
            # "fetch" syncs the session's identity map from RETURNING, so a
            # caller reusing the session reads the applied state, not a
            # cached pre-transition row.
            .execution_options(synchronize_session="fetch")
        )
        if result.scalar_one_or_none() is None:
            await self._session.rollback()
            return False
        await self._session.commit()
        return True

    async def rotate_credentials_if_unchanged(
        self,
        provider_key: ProviderKey | str,
        account_key: str,
        *,
        expected_access_token_encrypted: bytes,
        expected_last_refresh: datetime,
        expected_provider_project_id: str | None,
        expected_identity_subject: str | None = None,
        access_token: str,
        refresh_token: str | None,
        access_expires_at: datetime,
        id_token: str | None = None,
        commit: bool = True,
    ) -> tuple[bytes, datetime] | None:
        """Rotate only the same active generation, optionally inside a catalog handoff."""

        provider_value = self._resolve_provider_key(provider_key)
        if not access_token.strip() or (refresh_token is not None and not refresh_token.strip()):
            raise AccountProviderError("Provider credential rotation requires non-empty tokens")
        encrypted_access = self._encryptor.encrypt(access_token)
        refreshed_at = utcnow()
        stmt = (
            update(ProviderAccount)
            .where(ProviderAccount.provider_key == provider_value)
            .where(ProviderAccount.account_key == account_key)
            .where(ProviderAccount.state == ProviderAccountState.ACTIVE.value)
            .where(ProviderAccount.provider_project_id == expected_provider_project_id)
            .where(grant_subject_matches(provider_value, expected_identity_subject))
            .where(ProviderAccount.access_token_encrypted == expected_access_token_encrypted)
            .where(ProviderAccount.last_refresh == expected_last_refresh)
            .values(
                access_token_encrypted=encrypted_access,
                last_refresh=refreshed_at,
                access_expires_at=to_utc_naive(access_expires_at),
            )
        )
        if refresh_token is not None:
            stmt = stmt.values(refresh_token_encrypted=self._encryptor.encrypt(refresh_token))
        if id_token is not None:
            stmt = stmt.values(id_token_encrypted=self._encryptor.encrypt(id_token))
        result = await self._session.execute(
            stmt.returning(ProviderAccount.account_key).execution_options(synchronize_session="fetch")
        )
        if result.scalar_one_or_none() is None:
            if commit:
                await self._session.rollback()
            return None
        if provider_value == ProviderKey.GEMINI.value:
            await invalidate_project_inventory(self._session, provider_value, account_key)
        if commit:
            await self._session.commit()
        return encrypted_access, refreshed_at

    async def set_provider_project_id_if_unchanged(
        self,
        provider_key: ProviderKey | str,
        account_key: str,
        *,
        expected_access_token_encrypted: bytes,
        provider_project_id: str,
        expected_provider_project_id: str | None = None,
        expected_identity_subject: str | None = None,
    ) -> bool:
        """Change the observed project once, preserving proof on an idempotent retry."""
        provider_value = self._resolve_provider_key(provider_key)
        if not provider_project_id.strip():
            raise AccountProviderError("A provider project must be non-empty")
        grant = (
            ProviderAccount.provider_key == provider_value,
            ProviderAccount.account_key == account_key,
            ProviderAccount.access_token_encrypted == expected_access_token_encrypted,
            grant_subject_matches(provider_value, expected_identity_subject),
        )
        if expected_provider_project_id != provider_project_id:
            changed = await self._session.scalar(
                update(ProviderAccount)
                .where(*grant, ProviderAccount.provider_project_id == expected_provider_project_id)
                .values(provider_project_id=provider_project_id)
                .returning(ProviderAccount.account_key)
                .execution_options(synchronize_session="fetch")
            )
            if changed is not None:
                await invalidate_project_inventory(self._session, provider_value, account_key)
                await self._session.commit()
                return True
        matching = await self._session.scalar(
            select(ProviderAccount.account_key).where(
                *grant, ProviderAccount.provider_project_id == provider_project_id
            )
        )
        if matching is None:
            await self._session.rollback()
            return False
        await self._session.commit()
        return True

    async def set_state(
        self,
        provider_key: ProviderKey | str,
        account_key: str,
        target: ProviderAccountState,
    ) -> ProviderAccountStateChange | None:
        """Move one stored account's lifecycle state to `target`, state-only.

        The declared graph (`states.ACCOUNT_STATE_TRANSITIONS`) is the only
        enforcer: a same-state request is an idempotent no-op that writes
        nothing and reports `changed=False`, and an undeclared move raises
        `ProviderStateTransitionError` before any write. A missing row
        answers `None` so the caller decides the not-found surface. The
        write touches the state column alone -- credentials, metadata,
        identity subject and last-refresh stay exactly as stored -- and
        commits and refreshes before returning, so a caller reusing the
        session reads the applied state. Errors carry only provider keys,
        account keys and state names.
        """

        provider_value = self._resolve_provider_key(provider_key)
        row = await self._session.get(ProviderAccount, (provider_value, account_key))
        if row is None:
            return None
        current = self._declared_state(row)
        if current is target:
            return ProviderAccountStateChange(current=current, target=target, changed=False)
        transition_account_state(current, target)
        row.state = target.value
        await self._session.commit()
        await self._session.refresh(row)
        return ProviderAccountStateChange(current=current, target=target, changed=True)

    def to_snapshot(self, row: ProviderAccount) -> ProviderAccountSnapshot:
        """Map a stored row onto the immutable domain snapshot of its identity.

        The provider descriptor comes from the configured registry, so an
        unknown stored provider key fails here instead of fabricating a
        descriptor; the lifecycle state maps onto `ProviderAccountState` or
        raises a safe error.
        """

        return ProviderAccountSnapshot(
            provider=self._registry.get(row.provider_key),
            account_key=row.account_key,
            state=self._declared_state(row),
        )

    def decrypt_credentials(self, row: ProviderAccount) -> ProviderAccountCredentials:
        """Decrypt the stored credential ciphertext for immediate upstream use.

        A NULL refresh column decrypts to `None`; the other credential
        columns are required on every row and decrypt to their values.
        """

        return ProviderAccountCredentials(
            access_token=self._encryptor.decrypt(row.access_token_encrypted),
            refresh_token=None
            if row.refresh_token_encrypted is None
            else self._encryptor.decrypt(row.refresh_token_encrypted),
            id_token=None if row.id_token_encrypted is None else self._encryptor.decrypt(row.id_token_encrypted),
        )

    def _resolve_provider_key(self, provider_key: ProviderKey | str) -> str:
        return self._registry.get(provider_key).key.value

    def _declared_state(self, row: ProviderAccount) -> ProviderAccountState:
        try:
            return ProviderAccountState(row.state)
        except ValueError:
            raise AccountProviderError(
                f"provider account row {row.provider_key!r} carries an undeclared lifecycle state {row.state!r}"
            ) from None
