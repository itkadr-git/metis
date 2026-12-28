from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import timedelta

from app.core.clients.grok import GrokModelInfo
from app.core.openai.model_registry import MODEL_SOURCE_KIND_GROK_SUBSCRIPTION
from app.core.utils.time import utcnow
from app.db.models import ModelSource, ModelSourceModel, ProviderAccountModelSync, ProviderModelSourceBinding
from app.modules.account_providers.schemas import GrokCatalogPreview, GrokSourceCandidate
from app.modules.model_sources.catalog import GROK_MODEL_ID_PREFIX, grok_mapping_id
from app.modules.model_sources.grok_catalog_repository import CatalogAttempt
from app.modules.model_sources.grok_policy import GROK_MANAGED_SOURCE_ID
from app.modules.model_sources.schemas import ModelSourceResponse
from app.modules.model_sources.service import GROK_SUBSCRIPTION_SOURCE_BASE_URL, is_grok_public_model_id


@dataclass(frozen=True, slots=True)
class GrokMappingChanges:
    additions: list[GrokModelInfo]
    retained: list[str]
    disabled: list[str]
    unconfirmed: list[str]
    conflicts: list[str]


def grok_mapping_changes(existing: Sequence[ModelSourceModel], models: Sequence[GrokModelInfo]) -> GrokMappingChanges:
    observed = {info.model: info for info in models}
    mapped = {row.model: grok_mapping_id(row) for row in existing}
    retained: list[str] = []
    disabled: list[str] = []
    unconfirmed: list[str] = []
    for row in existing:
        if not row.is_enabled or not row.supports_streaming:
            disabled.append(row.model)
        elif mapped[row.model] in observed:
            retained.append(row.model)
        else:
            unconfirmed.append(row.model)
    additions: list[GrokModelInfo] = []
    conflicts: list[str] = []
    for upstream in sorted(set(observed).difference(mapped.values())):
        public = GROK_MODEL_ID_PREFIX + upstream
        if public in mapped:
            conflicts.append(public)
        else:
            additions.append(observed[upstream])
    return GrokMappingChanges(additions, sorted(retained), sorted(disabled), sorted(unconfirmed), conflicts)


def compatible_grok_source(source: ModelSource) -> bool:
    return (
        source.kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION
        and source.base_url == GROK_SUBSCRIPTION_SOURCE_BASE_URL
        and source.api_key_encrypted is None
        and source.supports_responses
        and not source.supports_chat_completions
        and not source.supports_audio_transcriptions
        and not source.supports_embeddings
        and not source.supports_decisions
        and not source.supports_systemone
        and all(is_grok_public_model_id(row.model) and grok_mapping_id(row) for row in source.models)
    )


def _candidates(sources: list[ModelSource]) -> list[GrokSourceCandidate]:
    return [
        GrokSourceCandidate(id=row.id, name=row.name, is_enabled=row.is_enabled, compatible=compatible_grok_source(row))
        for row in sources
    ]


def source_choice(
    sources: list[ModelSource],
    source_id: str | None,
    sync: ProviderAccountModelSync | None,
    binding: ProviderModelSourceBinding | None,
) -> ModelSource | GrokCatalogPreview | None:
    if sync and sync.status == "syncing" and utcnow() - sync.attempted_at < timedelta(minutes=1):
        return GrokCatalogPreview(status="syncing")
    if source_id is None and binding is not None:
        source_id = binding.source_id
    if source_id is None and (len(sources) > 1 or (binding is not None and sources)):
        return GrokCatalogPreview(status="choose_source", candidates=_candidates(sources))
    source = next((row for row in sources if source_id is None or row.id == source_id), None)
    if source is None:
        if source_id is not None:
            return GrokCatalogPreview(status="source_missing", candidates=_candidates(sources))
        return None
    if not source.is_enabled:
        return GrokCatalogPreview(status="source_disabled", source_id=source.id, candidates=_candidates(sources))
    if not compatible_grok_source(source):
        return GrokCatalogPreview(status="source_invalid", source_id=source.id, candidates=_candidates(sources))
    return source


def configuration_revision(
    grant: CatalogAttempt,
    sync: ProviderAccountModelSync | None,
    sources: Sequence[ModelSource],
    binding: ProviderModelSourceBinding | None,
) -> str:
    # Compare immutable values, not ORM instances that populate_existing mutates on reread.
    state = hashlib.sha256()
    generation = [
        grant.account_key,
        grant.last_refresh.isoformat(),
        grant.provider_project_id,
        sync.attempt_id if sync else None,
        sync.status if sync else None,
        binding is not None,
        binding.source_id if binding else None,
    ]
    state.update(json.dumps(generation).encode())
    state.update(grant.ciphertext)
    for row in sources:
        source = ModelSourceResponse.model_validate(row, from_attributes=True)
        source.models.sort(key=lambda model: model.model)
        state.update(source.model_dump_json().encode())
        state.update(bytes([row.api_key_encrypted is not None]))
    return state.hexdigest()


def review_stem(configuration: str, source_id: str) -> str:
    # Detect a superseded grant or a different selection before contacting the provider.
    return hashlib.sha256(json.dumps([configuration, source_id]).encode()).hexdigest()[:32]


def preview_revision(configuration: str, source_id: str, models: Sequence[GrokModelInfo]) -> str:
    catalog = [asdict(item) for item in sorted(models, key=lambda item: item.model)]
    revision = hashlib.sha256(json.dumps([configuration, source_id, catalog], sort_keys=True).encode()).hexdigest()
    return review_stem(configuration, source_id) + revision[:32]


def preview_changes(
    sources: list[ModelSource],
    selected: ModelSource | None,
    models: Sequence[GrokModelInfo],
    configuration: str,
    binding: ProviderModelSourceBinding | None,
) -> GrokCatalogPreview:
    changes = grok_mapping_changes(selected.models if selected else (), models)
    source_id = selected.id if selected else GROK_MANAGED_SOURCE_ID
    revision = preview_revision(configuration, source_id, models)
    current_id = (
        binding.source_id
        if binding is not None
        else next((source.id for source in sources if source.id == GROK_MANAGED_SOURCE_ID), None)
    )
    if selected is None:
        action = "create"
    elif source_id == current_id:
        action = "reuse"
    else:
        action = "adopt"
    return GrokCatalogPreview(
        status="model_conflict" if changes.conflicts else "ready",
        action=None if changes.conflicts else action,
        revision=None if changes.conflicts else revision,
        source_id=source_id,
        current_source_id=current_id,
        candidates=_candidates(sources),
        added_models=[GROK_MODEL_ID_PREFIX + info.model for info in changes.additions],
        retained_models=changes.retained,
        disabled_models=changes.disabled,
        unconfirmed_models=changes.unconfirmed,
        conflicts=changes.conflicts,
    )
