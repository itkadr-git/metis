"""Project-bound Gemini configuration and live access to stored mappings."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import REAL_SCHEDULER, Scheduler
from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.model_registry import MODEL_SOURCE_KIND_GEMINI_API
from app.core.utils.time import utcnow
from app.db.models import (
    ApiKeyModelSourceAssignment,
    ModelSource,
    ModelSourceModel,
    ProviderAccount,
    ProviderAccountModelSync,
)
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.repository import confirmed_provider_models
from app.modules.account_providers.schemas import GeminiSetupStatus
from app.modules.account_providers.serving import ServingOwner
from app.modules.account_providers.states import ProviderAccountState
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeyInvalidError, ApiKeysService
from app.modules.model_sources.forwarding import (
    SOURCE_CONNECT_DEADLINE_SECONDS,
    ModelSourceForwardingError,
    SourceTerminalFailure,
)
from app.modules.model_sources.gemini_catalog import ProjectApproval, approved_gemini_project
from app.modules.model_sources.gemini_mapping import (
    GEMINI_API_BASE,
    GEMINI_PREFIX,
    GeminiImageOperation,
    GeminiMapping,
    GeminiModel,
    gemini_source_id,
    matches_gemini_project,
    stored_gemini_mapping,
    valid_gemini_name,
    valid_gemini_slug,
)
from app.modules.model_sources.gemini_pricing import GeminiImageRates, gemini_text_priced
from app.modules.model_sources.gemini_tools import GeminiToolScope
from app.modules.model_sources.gemini_transport import (
    GEMINI_LOOKUP_UNAVAILABLE,
    GeminiApiAccess,
    gemini_error,
)
from app.modules.model_sources.gemini_vision import (
    GEMINI_VISION,
    GeminiCatalogEntry,
    GeminiVisionCheck,
    GeminiVisionIndex,
    GeminiVisionKey,
    ImageAvailability,
    ImageInputAvailability,
)

_CONFLICT = SourceTerminalFailure(409, "gemini_source_conflict", "Review the existing Gemini source and mappings.")
_UNAVAILABLE = SourceTerminalFailure(403, "gemini_model_unavailable", "Gemini model access is unavailable.")
_DISABLED = SourceTerminalFailure(409, "gemini_source_disabled", "The Gemini source or mapping is disabled.")
_ASSIGNED = SourceTerminalFailure(409, "gemini_source_assigned", "Review existing Gemini client assignments.")


@dataclass(frozen=True, slots=True, repr=False)
class _Preparation:
    mapping: GeminiMapping
    verify_operator: Callable[[AsyncSession], Awaitable[None]]

    async def check(self, session: AsyncSession, source: ModelSource, *, adding: bool) -> None:
        if not adding:
            if not any(row.model == self.mapping.public.name and row.is_enabled for row in source.models):
                raise gemini_error(_DISABLED)
            return
        assigned = select(ApiKeyModelSourceAssignment.source_id).where(
            ApiKeyModelSourceAssignment.source_id == source.id
        )
        if await session.scalar(select(assigned.exists())):
            raise gemini_error(_ASSIGNED)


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


def gemini_setup_state(
    account: ProviderAccount,
    project: str,
    source: ModelSource | None,
    sync: ProviderAccountModelSync | None,
    observed: set[str],
    permitted: set[str],
) -> tuple[GeminiSetupStatus, list[str]]:
    if account.state not in (ProviderAccountState.ACTIVE.value, ProviderAccountState.REAUTH_REQUIRED.value):
        return "account_inactive", []
    refusal = (
        sync.status
        if sync is not None and sync.grant_refreshed_at is None and sync.attempted_at >= account.last_refresh
        else None
    )
    if refusal == "reauth_required":
        return "grant_rejected", []
    if (
        account.state == ProviderAccountState.REAUTH_REQUIRED.value
        or account.access_expires_at is None
        or account.access_expires_at <= utcnow()
    ):
        return "reauth_required", []
    if refusal == "project_denied":
        return "project_denied", []
    if sync is None or sync.grant_refreshed_at != account.last_refresh or sync.last_success_at is None:
        return "not_synced", []
    confirmed = observed & permitted
    if not confirmed:
        return "not_synced", []
    if source is None:
        return "not_configured", []
    if not matches_gemini_project(source, project):
        return "review_required", []
    if not source.is_enabled:
        return "source_disabled", []
    try:
        mappings = _mappings(source)
    except ModelSourceForwardingError:
        return "review_required", []
    enabled: list[str] = []
    missing: GeminiSetupStatus = "not_configured"
    for row in source.models:
        native = mappings[row.model].upstream
        if native not in permitted and row.model.removeprefix(GEMINI_PREFIX) not in permitted:
            continue
        if row.model != GEMINI_PREFIX + native:
            return "review_required", []
        if native not in confirmed:
            missing = "not_synced"
        elif not row.is_enabled:
            missing = "source_disabled"
        else:
            enabled.append(row.model)
    return ("configured", sorted(enabled)) if enabled else (missing, [])


def _missing(
    source: ModelSource, confirmed: set[str], requested: tuple[GeminiMapping, ...] | None
) -> list[ModelSourceModel]:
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
            or any(
                type(flag) is not bool
                for flag in (model.streaming, model.tools, model.vision, model.image_generation, model.image_edit)
            )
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
        metadata: dict[str, str | bool | dict[str, int | float]] = {"upstream_model": item.upstream}
        if item.image_rates is not None:
            if not isinstance(item.image_rates, GeminiImageRates) or not (model.image_generation or model.image_edit):
                raise gemini_error(_UNAVAILABLE)
            metadata["image_rates"] = item.image_rates.metadata()
        if model.image_generation:
            metadata["image_generation"] = True
        if model.image_edit:
            metadata["image_edit"] = True
        additions.append(
            ModelSourceModel(
                model=model.name,
                is_enabled=True,
                supports_streaming=model.streaming,
                supports_tools=model.tools,
                supports_vision=model.vision,
                raw_metadata_json=json.dumps(metadata, separators=(",", ":")),
            )
        )
    return additions


@dataclass(frozen=True, slots=True, repr=False)
class _Snapshot:
    access: GeminiApiAccess
    eligible: dict[str, GeminiMapping]

    def scope(self, owner: ServingOwner, model: str, session_id: str) -> GeminiToolScope:
        return GeminiToolScope.for_key(
            self.access.key,
            owner=owner,
            key_generation=self.access.key_generation,
            source_id=self.access.source.id,
            public_model=model,
            upstream_model=self.eligible[model].upstream,
            session_id=session_id,
        )


@dataclass(frozen=True, slots=True, repr=False)
class GeminiProjectSource:
    owner: ServingOwner
    session_factory: Callable[[], AsyncSession]
    resolve_approved_project: ProjectApproval
    scheduler: Scheduler = REAL_SCHEDULER
    vision: GeminiVisionIndex = GEMINI_VISION

    async def _inventory(
        self, session: AsyncSession, project: str, *, lock: bool = False, require_expiry: bool = False
    ) -> set[str]:
        account = await session.get(
            ProviderAccount,
            (ProviderKey.GEMINI.value, self.owner.account_key),
            with_for_update=lock,
            populate_existing=lock,
        )
        if account is None or (require_expiry and account.access_expires_at is None):
            return set()
        if not self.owner.matches(
            account.provider_key,
            account.account_key,
            account.last_refresh,
            account.access_token_encrypted,
            account.provider_project_id,
            identity_subject=account.identity_subject,
        ):
            return set()
        return await confirmed_provider_models(
            session, ProviderKey.GEMINI, allowed_account_keys={self.owner.account_key}, provider_project_id=project
        )

    async def configure(self, mappings: tuple[GeminiMapping, ...] | None = None) -> str:
        return await self._configure(mappings, None)

    async def prepare_model(self, model: str, *, verify_operator: Callable[[AsyncSession], Awaitable[None]]) -> str:
        mapping = GeminiMapping(GeminiModel(GEMINI_PREFIX + model), model)
        return await self._configure((mapping,), _Preparation(mapping, verify_operator))

    async def _configure(self, mappings: tuple[GeminiMapping, ...] | None, preparation: _Preparation | None) -> str:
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
                    additions = _missing(source, confirmed, mappings)
                    if preparation is not None:
                        await preparation.check(session, source, adding=bool(additions))
                    source.models.extend(additions)
                    await session.flush()
                    if preparation is not None:
                        await preparation.verify_operator(session)
                        current = await self._inventory(session, project, lock=True, require_expiry=True)
                        if preparation.mapping.upstream not in current:
                            raise gemini_error(_UNAVAILABLE)
                    await approved_gemini_project(self.owner, self.resolve_approved_project, self.scheduler)
        except (SQLAlchemyError, TimeoutError):
            raise gemini_error(GEMINI_LOOKUP_UNAVAILABLE) from None
        return source_id

    async def _snapshot(self, key_id: str) -> _Snapshot | None:
        project = await approved_gemini_project(self.owner, self.resolve_approved_project, self.scheduler)
        source_id = gemini_source_id(project)
        try:
            async with self.scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
                async with self.session_factory() as session:
                    key, generation = await ApiKeysService(ApiKeysRepository(session)).review_access(key_id)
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
                    catalog_at = None
                    if any(
                        item.public.vision or item.public.image_generation or item.public.image_edit
                        for item in eligible.values()
                    ):
                        sync = await session.get(
                            ProviderAccountModelSync, (self.owner.provider_key, self.owner.account_key)
                        )
                        if sync is not None and sync.grant_refreshed_at == self.owner.last_refresh:
                            catalog_at = sync.last_success_at
                    session.expunge_all()
                if eligible:
                    await approved_gemini_project(self.owner, self.resolve_approved_project, self.scheduler)
                return _Snapshot(GeminiApiAccess(key, source, project, generation, catalog_at), eligible)
        except ApiKeyInvalidError:
            return None
        except (SQLAlchemyError, TimeoutError, ValueError, RecursionError):
            raise gemini_error(GEMINI_LOOKUP_UNAVAILABLE) from None

    async def discover(self, key_id: str) -> tuple[GeminiCatalogEntry, ...]:
        snapshot = await self._snapshot(key_id)
        if snapshot is None:
            return ()
        rows = {row.model: row for row in snapshot.access.source.models}
        catalog_at = snapshot.access.catalog_at
        entries: list[GeminiCatalogEntry] = []
        for name, mapping in sorted(snapshot.eligible.items()):
            model = mapping.public
            row = rows[name]
            needs_price = snapshot.access.key.has_cost_limit_for(name)
            text_allowed = not needs_price or gemini_text_priced(row)
            output_allowed = not needs_price or mapping.image_rates is not None
            image_input: ImageInputAvailability = "disabled"
            generation: ImageAvailability = "unsupported"
            edit: ImageAvailability = "unsupported"
            if catalog_at is not None and (model.vision or model.image_generation or model.image_edit):
                scope = snapshot.scope(self.owner, name, "")
                if model.vision:
                    key = GeminiVisionKey.for_mapping(scope, row, catalog_at)
                    image_input = self.vision.state(key) if text_allowed else "pricing_unavailable"
                if model.image_generation:
                    key = GeminiVisionKey.for_mapping(scope, row, catalog_at, "generation", mapping.image_rates)
                    generation = self.vision.state(key) if output_allowed else "pricing_unavailable"
                if model.image_edit:
                    key = GeminiVisionKey.for_mapping(scope, row, catalog_at, "edit", mapping.image_rates)
                    edit = self.vision.state(key) if output_allowed else "pricing_unavailable"
            entries.append(
                GeminiCatalogEntry(
                    name,
                    model.streaming,
                    model.tools,
                    image_input,
                    generation,
                    edit,
                    responses="available" if text_allowed else "pricing_unavailable",
                    context_window=row.context_window,
                    max_output_tokens=row.max_output_tokens,
                )
            )
        return tuple(entries)

    @staticmethod
    def vision_key(
        scope: GeminiToolScope, access: GeminiApiAccess, operation: GeminiImageOperation | None = None
    ) -> GeminiVisionKey:
        mapping = scope.require_mapping(
            access.source, stream=False, vision=operation is None, tools=False, image_operation=operation
        )
        if access.catalog_at is None:
            raise gemini_error(_UNAVAILABLE)
        row = next(row for row in access.source.models if row.model == scope.public_model)
        return GeminiVisionKey.for_mapping(
            scope, row, access.catalog_at, operation, mapping.image_rates if operation is not None else None
        )

    async def select(self, key_id: str, model: str, session_id: str) -> tuple[GeminiToolScope, GeminiApiAccess]:
        snapshot = await self._snapshot(key_id)
        if snapshot is None or model not in snapshot.eligible:
            raise gemini_error(_UNAVAILABLE)
        return snapshot.scope(self.owner, model, session_id), snapshot.access

    async def resolve(
        self, scope: GeminiToolScope, *, vision_check: GeminiVisionCheck | None = None
    ) -> GeminiApiAccess | None:
        if self.owner != scope.owner:
            return None
        snapshot = await self._snapshot(scope.api_key_id)
        if snapshot is None or scope.public_model not in snapshot.eligible:
            return None
        current = snapshot.scope(self.owner, scope.public_model, scope.session_id)
        if current != scope:
            return None
        if vision_check is not None:
            if snapshot.access.catalog_at is None:
                return None
            try:
                key = self.vision_key(current, snapshot.access, vision_check.key.operation)
            except ClientPayloadError:
                return None
            if self.vision.current(key) is not vision_check:
                return None
        return snapshot.access
