"""Project-bound Gemini configuration and live access to stored mappings."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import REAL_SCHEDULER, Scheduler
from app.core.openai.model_registry import MODEL_SOURCE_KIND_GEMINI_API
from app.db.models import ModelSource, ModelSourceModel, ProviderAccount
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.repository import confirmed_provider_models
from app.modules.account_providers.serving import ServingOwner
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeyInvalidError, ApiKeysService
from app.modules.model_sources.forwarding import SOURCE_CONNECT_DEADLINE_SECONDS, SourceTerminalFailure
from app.modules.model_sources.gemini_catalog import ProjectApproval, approved_gemini_project
from app.modules.model_sources.gemini_mapping import (
    GEMINI_API_BASE,
    GEMINI_PREFIX,
    GeminiMapping,
    GeminiModel,
    gemini_source_id,
    matches_gemini_project,
    stored_gemini_mapping,
    valid_gemini_name,
    valid_gemini_slug,
)
from app.modules.model_sources.gemini_tools import GeminiToolScope
from app.modules.model_sources.gemini_transport import (
    GEMINI_LOOKUP_UNAVAILABLE,
    GeminiApiAccess,
    gemini_error,
)

_CONFLICT = SourceTerminalFailure(409, "gemini_source_conflict", "Review the existing Gemini source and mappings.")
_UNAVAILABLE = SourceTerminalFailure(403, "gemini_model_unavailable", "Gemini model access is unavailable.")
_DISABLED = SourceTerminalFailure(409, "gemini_source_disabled", "The Gemini source is disabled.")


def _mappings(source: ModelSource) -> dict[str, GeminiMapping]:
    by_name: dict[str, GeminiMapping] = {}
    native: set[str] = set()
    for row in source.models:
        mapping = stored_gemini_mapping(row)
        if mapping is None or row.model in by_name or mapping.upstream in native:
            raise gemini_error(_CONFLICT)
        by_name[row.model] = mapping
        native.add(mapping.upstream)
    return by_name


def _add_missing(source: ModelSource, confirmed: set[str], requested: tuple[GeminiMapping, ...] | None) -> None:
    existing = _mappings(source)
    reserved = {item.upstream for item in existing.values()}
    if requested is None:
        requested = tuple(
            GeminiMapping(GeminiModel(GEMINI_PREFIX + slug), slug) for slug in sorted(confirmed - reserved)
        )
    elif not requested:
        raise gemini_error(_UNAVAILABLE)
    additions: list[ModelSourceModel] = []
    names: set[str] = set()
    upstreams: set[str] = set()
    for item in requested:
        model = item.public
        if (
            not valid_gemini_name(model.name)
            or not valid_gemini_slug(item.upstream)
            or item.upstream not in confirmed
            or any(type(flag) is not bool for flag in (model.streaming, model.tools, model.vision))
        ):
            raise gemini_error(_UNAVAILABLE)
        if model.name in names or item.upstream in upstreams:
            raise gemini_error(_CONFLICT)
        names.add(model.name)
        upstreams.add(item.upstream)
        previous = existing.get(model.name)
        if previous is not None and previous.upstream == item.upstream:
            continue
        if previous is not None or item.upstream in reserved:
            raise gemini_error(_CONFLICT)
        additions.append(
            ModelSourceModel(
                model=model.name,
                is_enabled=True,
                supports_streaming=model.streaming,
                supports_tools=model.tools,
                supports_vision=model.vision,
                raw_metadata_json=json.dumps({"upstream_model": item.upstream}, separators=(",", ":")),
            )
        )
    source.models.extend(additions)


@dataclass(frozen=True, slots=True, repr=False)
class _Snapshot:
    access: GeminiApiAccess
    eligible: dict[str, GeminiMapping]


@dataclass(frozen=True, slots=True, repr=False)
class GeminiProjectSource:
    owner: ServingOwner
    session_factory: Callable[[], AsyncSession]
    resolve_approved_project: ProjectApproval
    scheduler: Scheduler = REAL_SCHEDULER

    async def _inventory(self, session: AsyncSession, project: str, *, lock: bool = False) -> set[str]:
        account = await session.get(
            ProviderAccount, (ProviderKey.GEMINI.value, self.owner.account_key), with_for_update=lock
        )
        if account is None or not self.owner.matches(
            account.provider_key,
            account.account_key,
            account.last_refresh,
            account.access_token_encrypted,
            account.provider_project_id,
        ):
            return set()
        return await confirmed_provider_models(
            session, ProviderKey.GEMINI, allowed_account_keys={self.owner.account_key}, provider_project_id=project
        )

    async def configure(self, mappings: tuple[GeminiMapping, ...] | None = None) -> str:
        project = await approved_gemini_project(self.owner, self.resolve_approved_project, self.scheduler)
        source_id = gemini_source_id(project)
        try:
            async with self.scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
                async with self.session_factory() as session, session.begin():
                    sqlite = session.get_bind().dialect.name == "sqlite"
                    if sqlite:
                        await session.execute(text("BEGIN IMMEDIATE"))
                    confirmed = await self._inventory(session, project, lock=True)
                    if not confirmed:
                        raise gemini_error(_UNAVAILABLE)
                    insert = sqlite_insert if sqlite else pg_insert
                    await session.execute(
                        insert(ModelSource)
                        .values(
                            id=source_id,
                            name="Gemini API",
                            kind=MODEL_SOURCE_KIND_GEMINI_API,
                            base_url=GEMINI_API_BASE,
                            supports_responses=True,
                            supports_chat_completions=False,
                        )
                        .on_conflict_do_nothing(index_elements=["id"])
                    )
                    source = await session.get(ModelSource, source_id, with_for_update=True)
                    if source is None or not matches_gemini_project(source, project):
                        raise gemini_error(_CONFLICT)
                    if not source.is_enabled:
                        raise gemini_error(_DISABLED)
                    _add_missing(source, confirmed, mappings)
        except (SQLAlchemyError, TimeoutError):
            raise gemini_error(GEMINI_LOOKUP_UNAVAILABLE) from None
        return source_id

    async def _snapshot(self, key_id: str) -> _Snapshot | None:
        project = await approved_gemini_project(self.owner, self.resolve_approved_project, self.scheduler)
        source_id = gemini_source_id(project)
        try:
            async with self.scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
                async with self.session_factory() as session:
                    key = await ApiKeysService(ApiKeysRepository(session)).get_key_by_id(key_id)
                    if not key.source_assignment_scope_enabled or source_id not in key.assigned_source_ids:
                        return None
                    source = await session.get(ModelSource, source_id)
                    if source is None or not matches_gemini_project(source, project) or not source.is_enabled:
                        return None
                    confirmed = await self._inventory(session, project)
                    configured = _mappings(source)
                    eligible = {
                        row.model: configured[row.model]
                        for row in source.models
                        if row.is_enabled
                        and configured[row.model].upstream in confirmed
                        and GeminiToolScope.permits(key, self.owner, source_id, row.model)
                    }
                    session.expunge_all()
                    return _Snapshot(GeminiApiAccess(key, source, project), eligible)
        except ApiKeyInvalidError:
            return None
        except (SQLAlchemyError, TimeoutError, ValueError, RecursionError):
            raise gemini_error(GEMINI_LOOKUP_UNAVAILABLE) from None

    async def discover(self, key_id: str) -> tuple[GeminiModel, ...]:
        snapshot = await self._snapshot(key_id)
        if snapshot is None:
            return ()
        return tuple(snapshot.eligible[name].public for name in sorted(snapshot.eligible))

    async def select(self, key_id: str, model: str, session_id: str) -> tuple[GeminiToolScope, ModelSource]:
        snapshot = await self._snapshot(key_id)
        if snapshot is None or model not in snapshot.eligible:
            raise gemini_error(_UNAVAILABLE)
        access = snapshot.access
        scope = GeminiToolScope.for_key(
            access.key,
            owner=self.owner,
            source_id=access.source.id,
            public_model=model,
            upstream_model=snapshot.eligible[model].upstream,
            session_id=session_id,
        )
        return scope, access.source

    async def resolve(self, scope: GeminiToolScope) -> GeminiApiAccess | None:
        if self.owner != scope.owner:
            return None
        snapshot = await self._snapshot(scope.api_key_id)
        if snapshot is None or scope.public_model not in snapshot.eligible:
            return None
        if snapshot.eligible[scope.public_model].upstream != scope.upstream_model:
            return None
        return snapshot.access
