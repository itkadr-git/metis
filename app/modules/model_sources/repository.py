from __future__ import annotations

from typing import Literal

from sqlalchemy import ColumnElement, Select, and_, delete, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, selectinload, with_expression

from app.core.openai.model_registry import (
    MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
    MODEL_SOURCE_KIND_GEMINI_API,
    MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
    MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
)
from app.db.models import ModelSource, ModelSourceModel, ProviderModelSourceBinding
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.model_sources.catalog import CURSOR_MODEL_ID_PREFIX, GROK_MODEL_ID_PREFIX

# JSON endpoints served only by model sources that opt in, with no
# subscription fallback. Each maps to the source's persisted capability flag.
SourceEndpointCapability = Literal["embeddings", "decisions", "systemone"]

_ENDPOINT_CAPABILITY_COLUMNS: dict[SourceEndpointCapability, InstrumentedAttribute[bool]] = {
    "embeddings": ModelSource.supports_embeddings,
    "decisions": ModelSource.supports_decisions,
    "systemone": ModelSource.supports_systemone,
}


_RESPONSES_SOURCE_KINDS = (
    MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
    MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
    MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
)


def _enablement_filter(only_disabled: bool) -> ColumnElement[bool]:
    """Enabled-state predicate for a per-capability source lookup.

    ``only_disabled`` selects the exact complement of the routable set: rows
    that match the model and the route shape but that an operator switched off,
    at the source or at the individual model. Routing needs that complement to
    tell "no source serves this model" apart from "the source that serves this
    model is switched off" -- the latter must not fall through to a
    subscription account, which rejects the model outright.
    """
    if only_disabled:
        return or_(ModelSource.is_enabled.is_(False), ModelSourceModel.is_enabled.is_(False))
    return and_(ModelSource.is_enabled.is_(True), ModelSourceModel.is_enabled.is_(True))


def _with_grok_binding(stmt: Select[ModelSource]) -> Select[ModelSource]:
    binding = ProviderModelSourceBinding
    return (
        stmt.outerjoin(binding, binding.provider_key == ProviderKey.GROK.value)
        .where(or_(binding.provider_key.is_(None), binding.source_id == ModelSource.id))
        .options(with_expression(ModelSource.bound_provider, binding.provider_key))
        .execution_options(populate_existing=True)
    )


class ModelSourcesRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_sources(self) -> list[ModelSource]:
        result = await self._session.execute(
            select(ModelSource)
            .options(selectinload(ModelSource.models))
            .where(ModelSource.kind != MODEL_SOURCE_KIND_GEMINI_API)
            .order_by(ModelSource.name)
        )
        return list(result.scalars().unique().all())

    async def list_enabled_sources(self) -> list[ModelSource]:
        result = await self._session.execute(
            select(ModelSource)
            .options(selectinload(ModelSource.models))
            .where(ModelSource.is_enabled.is_(True), ModelSource.kind != MODEL_SOURCE_KIND_GEMINI_API)
            .order_by(ModelSource.name, ModelSource.id)
        )
        return list(result.scalars().unique().all())

    async def cursor_configuration(
        self, *, managed_id: str, lock: bool = False
    ) -> tuple[list[ModelSource], ProviderModelSourceBinding | None]:
        if lock and self._session.get_bind().dialect.name == "postgresql":
            # The first source and binding do not yet have rows to lock. SQLite already holds the import write lock.
            await self._session.execute(
                text(
                    "LOCK TABLE model_sources, model_source_models, provider_model_source_bindings "
                    "IN SHARE ROW EXCLUSIVE MODE"
                )
            )
        sources = await self._session.scalars(
            select(ModelSource)
            .where(or_(ModelSource.kind == MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION, ModelSource.id == managed_id))
            .order_by(ModelSource.name, ModelSource.id)
            .execution_options(populate_existing=True)
        )
        binding = await self._session.get(ProviderModelSourceBinding, ProviderKey.CURSOR.value, populate_existing=True)
        return list(sources), binding

    async def create_bound_source(self, row: ModelSource, provider: ProviderKey) -> None:
        await self.create(row, commit=False)
        await self._session.flush()
        self._session.add(ProviderModelSourceBinding(provider_key=provider.value, source_id=row.id))

    async def get_by_id(self, source_id: str) -> ModelSource | None:
        result = await self._session.execute(
            select(ModelSource)
            .options(selectinload(ModelSource.models))
            .where(ModelSource.id == source_id, ModelSource.kind != MODEL_SOURCE_KIND_GEMINI_API)
        )
        return result.scalar_one_or_none()

    async def find_chat_source_for_model(
        self,
        model: str,
        *,
        allowed_source_ids: set[str] | None = None,
        require_streaming: bool = False,
        only_disabled: bool = False,
    ) -> ModelSource | None:
        stmt = (
            select(ModelSource)
            .options(selectinload(ModelSource.models))
            .join(ModelSourceModel, ModelSourceModel.source_id == ModelSource.id)
            .where(ModelSource.kind == "openai_compatible")
            .where(ModelSource.supports_chat_completions.is_(True))
            .where(ModelSourceModel.model == model)
            .where(ModelSourceModel.model.not_like(f"{CURSOR_MODEL_ID_PREFIX}%"))
            .where(_enablement_filter(only_disabled))
            .order_by(ModelSource.name, ModelSource.id)
            .limit(1)
        )
        if require_streaming:
            stmt = stmt.where(ModelSourceModel.supports_streaming.is_(True))
        if allowed_source_ids is not None:
            if not allowed_source_ids:
                return None
            stmt = stmt.where(ModelSource.id.in_(allowed_source_ids))
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def find_responses_source_for_model(
        self,
        model: str,
        *,
        allowed_source_ids: set[str] | None = None,
        require_streaming: bool = False,
        only_disabled: bool = False,
    ) -> ModelSource | None:
        stmt = (
            select(ModelSource)
            .options(selectinload(ModelSource.models))
            .join(ModelSourceModel, ModelSourceModel.source_id == ModelSource.id)
            .where(
                ModelSource.kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION
                if model.startswith(GROK_MODEL_ID_PREFIX)
                else (
                    ModelSource.kind == MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION
                    if model.startswith(CURSOR_MODEL_ID_PREFIX)
                    else ModelSource.kind.in_(_RESPONSES_SOURCE_KINDS)
                )
            )
            .where(ModelSource.supports_responses.is_(True))
            .where(ModelSourceModel.model == model)
            .where(_enablement_filter(only_disabled))
            .order_by(ModelSource.name, ModelSource.id)
            .limit(1)
        )
        if model.startswith(GROK_MODEL_ID_PREFIX):
            stmt = _with_grok_binding(stmt)
        if require_streaming:
            stmt = stmt.where(ModelSourceModel.supports_streaming.is_(True))
        if allowed_source_ids is not None:
            if not allowed_source_ids:
                return None
            stmt = stmt.where(ModelSource.id.in_(allowed_source_ids))
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def find_grok_subscription_claim_for_model(self, model: str) -> ModelSource | None:
        """The selected Grok owner, or a legacy claim before the first binding, regardless of enablement.

        The refusal guard's ownership probe: it ignores enablement, per-model
        enablement, streaming and API-key assignment, so routing can tell
        "no Grok source declares this model" apart from "a Grok source
        declares it but this request may not use it". Both answers must stay
        off the subscription accounts, which reject ``grok/<slug>`` models
        outright; the caller turns the second answer into its specific
        denial. The query matches the public exact id only -- the same
        ``ModelSourceModel.model`` equality the selection query uses.
        """
        stmt = (
            select(ModelSource)
            .options(selectinload(ModelSource.models))
            .join(ModelSourceModel, ModelSourceModel.source_id == ModelSource.id)
            .where(ModelSource.kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION)
            .where(ModelSourceModel.model == model)
            .order_by(ModelSource.name, ModelSource.id)
            .limit(1)
        )
        result = await self._session.execute(_with_grok_binding(stmt))
        return result.scalar_one_or_none()

    async def find_cursor_subscription_claim_for_model(self, model: str) -> ModelSource | None:
        stmt = (
            select(ModelSource)
            .options(selectinload(ModelSource.models))
            .join(ModelSourceModel, ModelSourceModel.source_id == ModelSource.id)
            .where(ModelSource.kind == MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION)
            .where(ModelSourceModel.model == model)
            .order_by(ModelSource.name, ModelSource.id)
            .limit(1)
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def find_audio_transcriptions_source_for_model(
        self,
        model: str,
        *,
        allowed_source_ids: set[str] | None = None,
    ) -> ModelSource | None:
        stmt = (
            select(ModelSource)
            .options(selectinload(ModelSource.models))
            .join(ModelSourceModel, ModelSourceModel.source_id == ModelSource.id)
            .where(ModelSource.kind == "openai_compatible")
            .where(ModelSource.is_enabled.is_(True))
            .where(ModelSource.supports_audio_transcriptions.is_(True))
            .where(ModelSourceModel.model == model)
            .where(ModelSourceModel.model.not_like(f"{CURSOR_MODEL_ID_PREFIX}%"))
            .where(ModelSourceModel.is_enabled.is_(True))
            .order_by(ModelSource.name, ModelSource.id)
            .limit(1)
        )
        if allowed_source_ids is not None:
            if not allowed_source_ids:
                return None
            stmt = stmt.where(ModelSource.id.in_(allowed_source_ids))
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def find_endpoint_source_for_model(
        self,
        model: str,
        *,
        capability: SourceEndpointCapability,
        allowed_source_ids: set[str] | None = None,
    ) -> ModelSource | None:
        stmt = (
            select(ModelSource)
            .options(selectinload(ModelSource.models))
            .join(ModelSourceModel, ModelSourceModel.source_id == ModelSource.id)
            .where(ModelSource.kind == "openai_compatible")
            .where(ModelSource.is_enabled.is_(True))
            .where(_ENDPOINT_CAPABILITY_COLUMNS[capability].is_(True))
            .where(ModelSourceModel.model == model)
            .where(ModelSourceModel.model.not_like(f"{CURSOR_MODEL_ID_PREFIX}%"))
            .where(ModelSourceModel.is_enabled.is_(True))
            .order_by(ModelSource.name, ModelSource.id)
            .limit(1)
        )
        if allowed_source_ids is not None:
            if not allowed_source_ids:
                return None
            stmt = stmt.where(ModelSource.id.in_(allowed_source_ids))
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def create(self, row: ModelSource, *, commit: bool = True) -> ModelSource:
        self._session.add(row)
        if commit:
            await self._session.commit()
            await self._session.refresh(row, attribute_names=["models"])
        return row

    async def delete(self, source_id: str) -> bool:
        result = await self._session.execute(
            select(ModelSource)
            .options(
                selectinload(ModelSource.models),
                selectinload(ModelSource.api_key_assignments),
            )
            .where(ModelSource.id == source_id, ModelSource.kind != MODEL_SOURCE_KIND_GEMINI_API)
        )
        row = result.scalar_one_or_none()
        if row is None:
            return False
        await self._session.delete(row)
        await self._session.commit()
        return True

    async def replace_models(
        self,
        source: ModelSource,
        models: list[ModelSourceModel],
        *,
        commit: bool = True,
    ) -> None:
        await self._session.execute(delete(ModelSourceModel).where(ModelSourceModel.source_id == source.id))
        for model in models:
            model.source_id = source.id
            self._session.add(model)
        if commit:
            await self._session.commit()
            await self._session.refresh(source, attribute_names=["models"])

    async def refresh_models(self, source: ModelSource) -> None:
        await self._session.refresh(source, attribute_names=["models"])

    async def commit(self) -> None:
        await self._session.commit()

    async def rollback(self) -> None:
        await self._session.rollback()
