from __future__ import annotations

from typing import Literal

from sqlalchemy import ColumnElement, and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, selectinload

from app.core.openai.model_registry import (
    MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
    MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
    MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
    MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
)
from app.db.models import ModelSource, ModelSourceModel

# JSON endpoints served only by model sources that opt in, with no
# subscription fallback. Each maps to the source's persisted capability flag.
SourceEndpointCapability = Literal["embeddings", "decisions", "systemone"]

_ENDPOINT_CAPABILITY_COLUMNS: dict[SourceEndpointCapability, InstrumentedAttribute[bool]] = {
    "embeddings": ModelSource.supports_embeddings,
    "decisions": ModelSource.supports_decisions,
    "systemone": ModelSource.supports_systemone,
}


# Route shapes served through the subscription source kinds. The Grok,
# Cursor and Gemini subscription kinds ride the same Responses query: their
# rows declare Responses support only, so the capability column keeps every
# other route shape (chat, audio, embeddings, decisions, system one) gated
# to ``openai_compatible`` sources alone.
_RESPONSES_SOURCE_KINDS = (
    MODEL_SOURCE_KIND_OPENAI_COMPATIBLE,
    MODEL_SOURCE_KIND_GROK_SUBSCRIPTION,
    MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
    MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION,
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


class ModelSourcesRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_sources(self) -> list[ModelSource]:
        result = await self._session.execute(
            select(ModelSource).options(selectinload(ModelSource.models)).order_by(ModelSource.name)
        )
        return list(result.scalars().unique().all())

    async def list_enabled_sources(self) -> list[ModelSource]:
        result = await self._session.execute(
            select(ModelSource)
            .options(selectinload(ModelSource.models))
            .where(ModelSource.is_enabled.is_(True))
            .order_by(ModelSource.name)
        )
        return list(result.scalars().unique().all())

    async def get_by_id(self, source_id: str) -> ModelSource | None:
        result = await self._session.execute(
            select(ModelSource).options(selectinload(ModelSource.models)).where(ModelSource.id == source_id)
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
            .where(ModelSource.kind.in_(_RESPONSES_SOURCE_KINDS))
            .where(ModelSource.supports_responses.is_(True))
            .where(ModelSourceModel.model == model)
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

    async def find_cursor_subscription_claim_for_model(self, model: str) -> ModelSource | None:
        """Any ``cursor_subscription`` source declaring ``model``, whatever its state.

        The Cursor counterpart of the Grok ownership probe: it ignores
        enablement, per-model enablement, streaming and API-key assignment,
        so routing can tell "no Cursor source declares this model" apart
        from "a Cursor source declares it but this request may not use it".
        Both answers keep the request off the subscription accounts, which
        reject ``cursor/<slug>`` ids outright.
        """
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

    async def find_grok_subscription_claim_for_model(self, model: str) -> ModelSource | None:
        """Any ``grok_subscription`` source declaring ``model``, whatever its state.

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
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def find_gemini_subscription_claim_for_model(self, model: str) -> ModelSource | None:
        """Any ``gemini_subscription`` source declaring ``model``, whatever its state.

        The Gemini counterpart of the Cursor and Grok ownership probes: it
        ignores enablement, per-model enablement, streaming and API-key
        assignment, so routing can tell "no Gemini source declares this
        model" apart from "a Gemini source declares it but this request may
        not use it". Both answers must stay off the Gemini provider accounts
        and every other provider's pool; the caller turns the second answer
        into its specific denial. The query matches the public exact id only
        -- the same ``ModelSourceModel.model`` equality the selection query
        uses.
        """
        stmt = (
            select(ModelSource)
            .options(selectinload(ModelSource.models))
            .join(ModelSourceModel, ModelSourceModel.source_id == ModelSource.id)
            .where(ModelSource.kind == MODEL_SOURCE_KIND_GEMINI_SUBSCRIPTION)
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
            .where(ModelSource.id == source_id)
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
