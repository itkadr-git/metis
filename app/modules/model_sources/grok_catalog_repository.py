from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import literal, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.openai.model_registry import MODEL_SOURCE_KIND_GROK_SUBSCRIPTION
from app.db.models import ModelSource, ModelSourceModel, ProviderAccountBillingSnapshot, ProviderModelSourceBinding
from app.db.models import ProviderAccountModelSync as Sync
from app.modules.account_providers.catalog_repository import CatalogAttempt as CatalogAttempt
from app.modules.account_providers.catalog_repository import ProviderCatalogRepository, model_observations
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.model_sources.grok_policy import GROK_MANAGED_SOURCE_ID

_PROVIDER = ProviderKey.GROK.value


class GrokCatalogRepository(ProviderCatalogRepository):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, ProviderKey.GROK)

    async def finish(self, attempt: CatalogAttempt, status: str, models: Sequence[str] | None = None) -> bool:
        return await super().finish(attempt, status, models or None)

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
