from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clients.cursor import CURSOR_BASE_URL
from app.core.openai.model_registry import MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION
from app.core.utils.time import utcnow
from app.db.models import ModelSource, ModelSourceModel, ProviderAccount, ProviderAccountModelSync
from app.modules.account_providers.catalog_repository import model_observations, record_imported_inventory
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.onboarding import OnboardedProviderAccount
from app.modules.account_providers.schemas import CursorSourceSetup
from app.modules.account_providers.states import ProviderAccountState
from app.modules.model_sources.catalog import CURSOR_MODEL_ID_PREFIX, GROK_UPSTREAM_MODEL_METADATA_KEY, grok_mapping_id
from app.modules.model_sources.repository import ModelSourcesRepository

_MANAGED_ID: Final = "src_cursor_subscription"


def _compatible(source: ModelSource) -> bool:
    return (
        source.kind == MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION
        and source.base_url == CURSOR_BASE_URL
        and source.api_key_encrypted is None
        and source.supports_responses
        and not source.supports_chat_completions
        and not source.supports_audio_transcriptions
        and not source.supports_embeddings
        and not source.supports_decisions
        and not source.supports_systemone
    )


async def _provision(repository: ModelSourcesRepository, models: tuple[str, ...]) -> list[ModelSource]:
    sources, binding = await repository.cursor_configuration(managed_id=_MANAGED_ID, lock=True)
    if not sources and binding is None:
        source = ModelSource(
            id=_MANAGED_ID,
            name="Cursor subscription",
            kind=MODEL_SOURCE_KIND_CURSOR_SUBSCRIPTION,
            base_url=CURSOR_BASE_URL,
            is_enabled=True,
            supports_responses=True,
            supports_chat_completions=False,
            models=[],
        )
        await repository.create_bound_source(source, ProviderKey.CURSOR)
        sources = [source]
    elif len(sources) == 1 and binding is not None and binding.source_id == sources[0].id == _MANAGED_ID:
        source = sources[0]
    else:
        return sources
    if not source.is_enabled or not _compatible(source):
        return sources
    # Disabled and renamed entries reserve both their public name and upstream ID.
    existing = {entry.model: grok_mapping_id(entry) for entry in source.models}
    for upstream in sorted(set(models).difference(existing.values())):
        public = CURSOR_MODEL_ID_PREFIX + upstream
        if public not in existing:
            source.models.append(
                ModelSourceModel(
                    model=public,
                    supports_streaming=True,
                    is_enabled=True,
                    raw_metadata_json=json.dumps({GROK_UPSTREAM_MODEL_METADATA_KEY: upstream}),
                )
            )
    return sources


def _setup(
    sources: list[ModelSource],
    state: str,
    refreshed: datetime,
    sync: ProviderAccountModelSync | None,
    models: set[str],
    *,
    expires: datetime | None = None,
) -> CursorSourceSetup:
    source = sources[0] if len(sources) == 1 and _compatible(sources[0]) else None
    setup = CursorSourceSetup(
        status="review_required",
        source_id=source.id if source else None,
        last_success_at=sync.last_success_at if sync else None,
    )
    if state == ProviderAccountState.REAUTH_REQUIRED.value or (expires is not None and expires <= utcnow()):
        setup.status = "reauth_required"
    elif state != ProviderAccountState.ACTIVE.value:
        setup.status = "account_inactive"
    elif sync is None or sync.grant_refreshed_at != refreshed or sync.last_success_at is None:
        setup.status = "not_synced"
    elif source is not None and not source.is_enabled:
        setup.status = "source_disabled"
    elif source is not None:
        setup.models = sorted(
            entry.model
            for entry in source.models
            if entry.is_enabled
            and entry.supports_streaming
            and entry.model.startswith(CURSOR_MODEL_ID_PREFIX)
            and grok_mapping_id(entry) in models
        )
        if setup.models:
            setup.status = "configured"
    return setup


async def save_cursor_catalog(
    session: AsyncSession, account: OnboardedProviderAccount, models: tuple[str, ...]
) -> CursorSourceSetup:
    refreshed = account.metadata.last_refresh
    if refreshed is None:
        raise ValueError("Missing Cursor grant generation")
    sync = await record_imported_inventory(session, ProviderKey.CURSOR, account.snapshot.account_key, refreshed, models)
    sources = await _provision(ModelSourcesRepository(session), models)
    return _setup(sources, account.snapshot.state.value, refreshed, sync, set(models))


async def cursor_source_setups(
    session: AsyncSession, accounts: Sequence[ProviderAccount]
) -> dict[str, CursorSourceSetup]:
    rows = {row.account_key: row for row in accounts if row.provider_key == ProviderKey.CURSOR.value}
    if not rows:
        return {}
    syncs, inventories = await model_observations(session, ProviderKey.CURSOR, list(rows))
    sources, _ = await ModelSourcesRepository(session).cursor_configuration(managed_id=_MANAGED_ID)
    return {
        key: _setup(
            sources,
            row.state,
            row.last_refresh,
            syncs.get(key),
            inventories.get(key, set()),
            expires=row.access_expires_at,
        )
        for key, row in rows.items()
    }
