from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import Select, and_, literal, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.openai.model_registry import MODEL_SOURCE_KIND_GROK_SUBSCRIPTION
from app.db.models import (
    ModelSource,
    ModelSourceModel,
    ProviderAccount,
    ProviderAccountBillingSnapshot,
    ProviderModelSourceBinding,
)
from app.db.models import ProviderAccountModelSync as Sync
from app.modules.account_providers.catalog_repository import CatalogAttempt as CatalogAttempt
from app.modules.account_providers.catalog_repository import ProviderCatalogRepository, model_observations
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.states import ProviderAccountState
from app.modules.model_sources.grok_policy import GROK_MANAGED_SOURCE_ID, GROK_RENEWAL_RETRY_DELAY

_PROVIDER = ProviderKey.GROK.value


class GrokCatalogRepository(ProviderCatalogRepository):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, ProviderKey.GROK)

    async def finish(self, attempt: CatalogAttempt, status: str, models: Sequence[str] | None = None) -> bool:
        return await super().finish(attempt, status, models or None)

    def _renewable(self, now: datetime) -> Select[str, str, str]:
        return (
            select(ProviderAccount.account_key, Sync.attempt_id, Sync.status)
            .join(Sync)
            .where(
                ProviderAccount.provider_key == _PROVIDER,
                ProviderAccount.state == ProviderAccountState.ACTIVE.value,
                ProviderAccount.access_expires_at <= now,
                ProviderAccount.identity_subject.is_not(None),
                ProviderAccount.identity_subject != "",
                ProviderAccount.refresh_token_encrypted.is_not(None),
                Sync.last_success_at.is_not(None),
                Sync.grant_refreshed_at == ProviderAccount.last_refresh,
                or_(
                    Sync.status.in_(("configured", "catalog_unavailable", "setup_failed")),
                    and_(Sync.status == "renewal_retry", Sync.attempted_at <= now - GROK_RENEWAL_RETRY_DELAY),
                ),
            )
        )

    async def renewal_candidates(self, now: datetime, *, limit: int) -> list[tuple[str, str, str]]:
        stmt = (
            self._renewable(now).order_by(ProviderAccount.access_expires_at, ProviderAccount.account_key).limit(limit)
        )
        return [(key, attempt, status) for key, attempt, status in await self._session.execute(stmt)]

    async def claim_renewal(self, account: ProviderAccount, previous: str, claim: str, now: datetime) -> bool:
        # A committed claim is consumed even if the worker loses the response to a rotating grant.
        current = (
            self._renewable(now)
            .where(
                ProviderAccount.account_key == account.account_key,
                ProviderAccount.last_refresh == account.last_refresh,
                ProviderAccount.identity_subject == account.identity_subject,
                ProviderAccount.provider_project_id == account.provider_project_id,
                ProviderAccount.access_expires_at == account.access_expires_at,
                ProviderAccount.access_token_encrypted == account.access_token_encrypted,
                ProviderAccount.refresh_token_encrypted == account.refresh_token_encrypted,
                Sync.attempt_id == previous,
            )
            .correlate(None)
        )
        claimed = await self._session.scalar(
            update(Sync)
            .where(
                Sync.provider_key == _PROVIDER,
                Sync.account_key == account.account_key,
                Sync.attempt_id == previous,
                current.exists(),
            )
            .values(attempt_id=claim, attempted_at=now, status="renewal_claimed")
            .returning(Sync.attempt_id)
            .execution_options(synchronize_session=False)
        )
        await self._session.commit()
        return claimed == claim

    async def lock_renewal(self, account: ProviderAccount, claim: str) -> Sync | None:
        if self._session.get_bind().dialect.name == "sqlite":
            await self._session.execute(text("BEGIN IMMEDIATE"))
        current = await self._session.scalar(
            select(ProviderAccount.account_key)
            .where(
                ProviderAccount.provider_key == _PROVIDER,
                ProviderAccount.account_key == account.account_key,
                ProviderAccount.state == ProviderAccountState.ACTIVE.value,
                ProviderAccount.identity_subject == account.identity_subject,
                ProviderAccount.provider_project_id == account.provider_project_id,
                ProviderAccount.access_expires_at == account.access_expires_at,
                ProviderAccount.last_refresh == account.last_refresh,
                ProviderAccount.access_token_encrypted == account.access_token_encrypted,
                ProviderAccount.refresh_token_encrypted == account.refresh_token_encrypted,
            )
            .with_for_update()
        )
        if current is None:
            return None
        return await self._session.scalar(
            select(Sync)
            .where(
                Sync.provider_key == _PROVIDER,
                Sync.account_key == current,
                Sync.attempt_id == claim,
                Sync.status == "renewal_claimed",
            )
            .with_for_update()
        )

    async def binding(self) -> ProviderModelSourceBinding | None:
        return await self._session.get(ProviderModelSourceBinding, _PROVIDER, populate_existing=True)

    async def bind(self, source_id: str) -> None:
        stmt = self._insert(ProviderModelSourceBinding).values(provider_key=_PROVIDER, source_id=source_id)
        await self._session.execute(
            stmt.on_conflict_do_update(index_elements=["provider_key"], set_={"source_id": source_id})
        )

    async def lock_for_apply(self, grant: CatalogAttempt) -> bool:
        if self._session.get_bind().dialect.name == "sqlite":
            await self._session.execute(text("BEGIN IMMEDIATE"))
        else:
            # Keep the same account -> sync -> sources lock order as catalog publication.
            await self._session.execute(self._active_grant(grant).with_for_update())
            await self._session.execute(
                select(Sync.attempt_id)
                .where(Sync.provider_key == _PROVIDER, Sync.account_key == grant.account_key)
                .with_for_update()
            )
            # The first binding and newly created sources have no row to lock yet.
            await self._session.execute(
                text("LOCK TABLE model_sources, model_source_models, provider_model_source_bindings IN EXCLUSIVE MODE")
            )
        return await self.grant_is_current(grant)

    async def observations(self, account_keys: Sequence[str]) -> tuple[dict[str, Sync], dict[str, set[str]]]:
        return await model_observations(self._session, ProviderKey.GROK, account_keys)

    async def billing_observations(self, account_keys: Sequence[str]) -> dict[str, ProviderAccountBillingSnapshot]:
        rows = await self._session.scalars(
            select(ProviderAccountBillingSnapshot)
            .where(
                ProviderAccountBillingSnapshot.provider_key == _PROVIDER,
                ProviderAccountBillingSnapshot.account_key.in_(account_keys),
            )
            .execution_options(populate_existing=True)
        )
        return {row.account_key: row for row in rows}

    async def save_billing(self, attempt: CatalogAttempt, snapshot_json: str, observed_at: datetime) -> bool:
        current_attempt = select(Sync.attempt_id).where(
            Sync.provider_key == _PROVIDER,
            Sync.account_key == attempt.account_key,
            Sync.attempt_id == attempt.attempt_id,
            Sync.status == "configured",
            self._active_grant(attempt).exists(),
        )
        values = select(
            literal(_PROVIDER).label("provider_key"),
            literal(attempt.account_key).label("account_key"),
            literal(snapshot_json).label("snapshot_json"),
            literal(observed_at).label("observed_at"),
            literal(attempt.last_refresh).label("grant_refreshed_at"),
        ).where(current_attempt.exists())
        stmt = self._insert(ProviderAccountBillingSnapshot).from_select(
            ["provider_key", "account_key", "snapshot_json", "observed_at", "grant_refreshed_at"],
            values,
        )
        result = await self._session.execute(
            stmt.on_conflict_do_update(
                index_elements=["provider_key", "account_key"],
                set_={
                    "snapshot_json": snapshot_json,
                    "observed_at": observed_at,
                    "grant_refreshed_at": attempt.last_refresh,
                },
                where=current_attempt.exists(),
            ).returning(ProviderAccountBillingSnapshot.account_key)
        )
        return result.scalar_one_or_none() == attempt.account_key

    async def sources(self, *, lock: bool = False) -> list[ModelSource]:
        stmt = (
            select(ModelSource)
            .where(
                or_(
                    ModelSource.kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
                    ModelSource.id == GROK_MANAGED_SOURCE_ID,
                )
            )
            .order_by(ModelSource.id)
            .execution_options(populate_existing=True)
        )
        if lock:
            stmt = stmt.with_for_update()
        return list(await self._session.scalars(stmt))

    async def insert_source(self, base_url: str) -> None:
        await self._session.execute(
            self._insert(ModelSource)
            .values(
                id=GROK_MANAGED_SOURCE_ID,
                kind=MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
                name="Grok subscription",
                base_url=base_url,
                supports_chat_completions=False,
                supports_responses=True,
                is_enabled=True,
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )

    async def insert_mappings(self, mappings: list[dict[str, str | int | None]]) -> None:
        if mappings:
            await self._session.execute(
                self._insert(ModelSourceModel).on_conflict_do_nothing(
                    index_elements=["source_id", "model"],
                ),
                mappings,
            )
