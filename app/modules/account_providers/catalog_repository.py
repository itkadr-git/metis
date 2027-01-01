from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from uuid import uuid4

from sqlalchemy import ColumnElement, Select, and_, delete, insert, literal, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils.time import utcnow
from app.db.models import ProviderAccount
from app.db.models import ProviderAccountModelCapability as Capability
from app.db.models import ProviderAccountModelSync as Sync
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.states import ProviderAccountState


def grant_subject_matches(provider_key: str, expected: str | None) -> ColumnElement[bool]:
    if provider_key == ProviderKey.GEMINI.value:
        return ProviderAccount.identity_subject == expected
    return true()


@dataclass(frozen=True, slots=True)
class CatalogAttempt:
    account_key: str
    last_refresh: datetime
    ciphertext: bytes = field(repr=False)
    attempt_id: str = field(default_factory=lambda: uuid4().hex)
    provider_project_id: str | None = field(default=None, repr=False)
    identity_subject: str | None = field(default=None, repr=False)

    @classmethod
    def from_account(cls, account: ProviderAccount) -> CatalogAttempt:
        return cls(
            account.account_key,
            account.last_refresh,
            account.access_token_encrypted,
            provider_project_id=account.provider_project_id,
            identity_subject=account.identity_subject if account.provider_key == ProviderKey.GEMINI.value else None,
        )


class ProviderCatalogRepository:
    def __init__(self, session: AsyncSession, provider: ProviderKey) -> None:
        self._session = session
        self._provider = provider
        self._insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert

    def _active_grant_filter(self, attempt: CatalogAttempt) -> ColumnElement[bool]:
        return and_(
            ProviderAccount.provider_key == self._provider.value,
            ProviderAccount.account_key == attempt.account_key,
            ProviderAccount.state == ProviderAccountState.ACTIVE.value,
            ProviderAccount.last_refresh == attempt.last_refresh,
            ProviderAccount.access_token_encrypted == attempt.ciphertext,
            ProviderAccount.provider_project_id == attempt.provider_project_id,
            grant_subject_matches(self._provider.value, attempt.identity_subject),
            or_(ProviderAccount.access_expires_at.is_(None), ProviderAccount.access_expires_at > utcnow()),
        )

    def _active_grant(self, attempt: CatalogAttempt) -> Select[str]:
        return select(ProviderAccount.account_key).where(self._active_grant_filter(attempt))

    async def grant_is_current(self, attempt: CatalogAttempt) -> bool:
        return await self._session.scalar(self._active_grant(attempt)) is not None

    async def latest_attempt(self, account_key: str) -> Sync | None:
        return await self._session.get(Sync, (self._provider.value, account_key), populate_existing=True)

    async def _lock_project_grant(self, attempt: CatalogAttempt) -> None:
        # SQLite serializes the conditional write; PostgreSQL also needs account-before-sync lock order.
        if self._provider == ProviderKey.GEMINI and self._session.get_bind().dialect.name == "postgresql":
            await self._session.execute(self._active_grant(attempt).with_for_update())

    async def begin(self, attempt: CatalogAttempt) -> bool:
        await self._lock_project_grant(attempt)
        now = utcnow()
        stmt = self._insert(Sync).from_select(
            ["provider_key", "account_key", "attempt_id", "attempted_at", "status"],
            self._active_grant(attempt).with_only_columns(
                ProviderAccount.provider_key,
                ProviderAccount.account_key,
                literal(attempt.attempt_id),
                literal(now),
                literal("syncing"),
            ),
        )
        result = await self._session.execute(
            stmt.on_conflict_do_update(
                index_elements=["provider_key", "account_key"],
                set_={"attempt_id": attempt.attempt_id, "attempted_at": now, "status": "syncing"},
            ).returning(Sync.attempt_id)
        )
        return result.scalar_one_or_none() == attempt.attempt_id

    async def finish(self, attempt: CatalogAttempt, status: str, models: Sequence[str] | None = None) -> bool:
        await self._lock_project_grant(attempt)
        pending = (
            update(Sync)
            .where(
                Sync.provider_key == self._provider.value,
                Sync.account_key == attempt.account_key,
                Sync.attempt_id == attempt.attempt_id,
                Sync.status == "syncing",
            )
            .execution_options(synchronize_session=False)
        )
        grant = self._active_grant_filter(attempt)
        stmt = pending.where(select(ProviderAccount.account_key).where(grant).exists()).values(status=status)
        if models is not None:
            stmt = stmt.values(last_success_at=utcnow(), grant_refreshed_at=attempt.last_refresh)
        elif status in ("reauth_required", "project_denied", "invalid_grant"):
            stmt = stmt.values(grant_refreshed_at=None)
        result = await self._session.execute(stmt.returning(Sync.attempt_id))
        if result.scalar_one_or_none() is None:
            await self._session.execute(pending.values(status="superseded"))
            return False
        if self._provider == ProviderKey.GEMINI and status == "reauth_required":
            await self._session.execute(
                update(ProviderAccount)
                .where(grant)
                .values(state=ProviderAccountState.REAUTH_REQUIRED.value)
                .execution_options(synchronize_session="fetch")
            )
        if models is not None:
            await replace_capabilities(self._session, self._provider, attempt.account_key, models)
        return True


async def invalidate_project_inventory(session: AsyncSession, provider_key: str, account_key: str) -> None:
    await session.execute(
        update(Sync)
        .where(Sync.provider_key == provider_key, Sync.account_key == account_key)
        .values(status="superseded", grant_refreshed_at=None, last_success_at=None)
        .execution_options(synchronize_session="fetch")
    )


async def replace_capabilities(
    session: AsyncSession, provider: ProviderKey, account_key: str, models: Sequence[str]
) -> None:
    await session.execute(
        delete(Capability).where(Capability.provider_key == provider.value, Capability.account_key == account_key)
    )
    if models:
        await session.execute(
            insert(Capability),
            [{"provider_key": provider.value, "account_key": account_key, "upstream_model": model} for model in models],
        )


async def model_observations(
    session: AsyncSession, provider: ProviderKey, account_keys: Sequence[str]
) -> tuple[dict[str, Sync], dict[str, set[str]]]:
    attempts = await session.scalars(
        select(Sync)
        .where(Sync.provider_key == provider.value, Sync.account_key.in_(account_keys))
        .execution_options(populate_existing=True)
    )
    rows = await session.execute(
        select(Capability.account_key, Capability.upstream_model).where(
            Capability.provider_key == provider.value, Capability.account_key.in_(account_keys)
        )
    )
    models: dict[str, set[str]] = defaultdict(set)
    for key, model in rows:
        models[key].add(model)
    return {row.account_key: row for row in attempts}, models


async def record_imported_inventory(
    session: AsyncSession, provider: ProviderKey, account_key: str, last_refresh: datetime, models: tuple[str, ...]
) -> Sync:
    sync = await session.get(Sync, (provider.value, account_key), populate_existing=True)
    if sync is None:
        sync = Sync(provider_key=provider.value, account_key=account_key)
        session.add(sync)
    sync.attempt_id = uuid4().hex
    sync.attempted_at = sync.last_success_at = utcnow()
    sync.grant_refreshed_at = last_refresh
    sync.status = "configured"
    await replace_capabilities(session, provider, account_key, models)
    return sync
