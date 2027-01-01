from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clients import grok
from app.core.clients.grok_billing import (
    GrokBillingSnapshot,
    get_grok_billing_snapshot,
    merge_grok_billing_snapshots,
)
from app.core.crypto import TokenEncryptor
from app.core.openai.model_registry import MODEL_SOURCE_KIND_GROK_SUBSCRIPTION, UpstreamModel
from app.core.scheduling.leader_election_handle import get_leader_election as _get_leader_election
from app.core.scheduling.task_shutdown import stop_task_after_grace
from app.core.upstream_proxy import UpstreamProxyRouteError, resolve_upstream_route
from app.core.utils.time import utcnow
from app.db.models import (
    ModelSource,
    ProviderAccount,
    ProviderAccountBillingSnapshot,
    ProviderAccountModelSync,
    ProviderModelSourceBinding,
)
from app.db.session import get_background_session
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository, confirmed_provider_models
from app.modules.account_providers.schemas import (
    GrokBillingObservation,
    GrokCatalogApplyRequest,
    GrokCatalogPreview,
    GrokSetupStatus,
    GrokSourceSetup,
)
from app.modules.account_providers.states import ProviderAccountState
from app.modules.model_sources.catalog import (
    GROK_MODEL_ID_PREFIX,
    GROK_UPSTREAM_MODEL_METADATA_KEY,
    grok_source_models_to_upstream_models,
    grok_streaming_mappings,
)
from app.modules.model_sources.grok_catalog_repository import CatalogAttempt, GrokCatalogRepository
from app.modules.model_sources.grok_policy import GROK_MANAGED_SOURCE_ID
from app.modules.model_sources.grok_reconciliation import (
    compatible_grok_source,
    configuration_revision,
    grok_mapping_changes,
    preview_changes,
    preview_revision,
    review_stem,
    source_choice,
)
from app.modules.model_sources.grok_recovery import grok_recovery
from app.modules.model_sources.service import GROK_SUBSCRIPTION_SOURCE_BASE_URL

logger = logging.getLogger(__name__)


def _account_block(row: ProviderAccount) -> Literal["reauth_required", "account_inactive"] | None:
    if row.state == ProviderAccountState.REAUTH_REQUIRED.value:
        return "reauth_required"
    if row.state != ProviderAccountState.ACTIVE.value:
        return "account_inactive"
    if row.access_expires_at is not None and row.access_expires_at <= utcnow():
        return "reauth_required"
    return None


def _managed_source(
    sources: list[ModelSource], binding: ProviderModelSourceBinding | None
) -> tuple[ModelSource | None, GrokSetupStatus | None]:
    if binding is not None:
        sources = [source for source in sources if source.id == binding.source_id]
    if not sources:
        return None, "review_required" if binding is not None else "not_synced"
    if len(sources) != 1:
        return None, "review_required"
    source = sources[0]
    if not source.is_enabled:
        return source, "source_disabled"
    if (binding is None and source.id != GROK_MANAGED_SOURCE_ID) or not compatible_grok_source(source):
        return source, "review_required"
    return source, None


def _stored_billing(row: ProviderAccountBillingSnapshot | None) -> GrokBillingSnapshot | None:
    if row is None:
        return None
    payload = json.loads(row.snapshot_json)
    payload["failed_windows"] = tuple(payload.get("failed_windows", ()))
    return GrokBillingSnapshot(**payload)


def _billing_view(row: ProviderAccountBillingSnapshot | None) -> GrokBillingObservation | None:
    if row is None:
        return None
    return GrokBillingObservation(**json.loads(row.snapshot_json), observed_at=row.observed_at)


async def managed_grok_catalog_source(session: AsyncSession, sources: list[ModelSource]) -> ModelSource | None:
    enabled = [source for source in sources if source.kind == MODEL_SOURCE_KIND_GROK_SUBSCRIPTION and source.is_enabled]
    if not enabled:
        return None
    source, blocked = _managed_source(enabled, await GrokCatalogRepository(session).binding())
    return None if blocked else source


async def list_unsupported_grok_models(session: AsyncSession, *, now: datetime) -> list[str] | None:
    source = await managed_grok_catalog_source(session, await GrokCatalogRepository(session).sources())
    if source is None:
        return None
    confirmed = await confirmed_provider_models(session, ProviderKey.GROK, now=now)
    return sorted(entry.model for entry, upstream in grok_streaming_mappings(source) if upstream not in confirmed)


async def list_grok_catalog_models(session: AsyncSession, sources: list[ModelSource]) -> list[UpstreamModel]:
    source = await managed_grok_catalog_source(session, sources)
    if source is None:
        return []
    confirmed = await confirmed_provider_models(session, ProviderKey.GROK)
    return grok_source_models_to_upstream_models([source], confirmed=confirmed)


async def _provision(repository: GrokCatalogRepository, models: Sequence[grok.GrokModelInfo]) -> None:
    sources = await repository.sources(lock=True)
    binding = await repository.binding()
    if not sources and binding is None:
        await repository.insert_source(GROK_SUBSCRIPTION_SOURCE_BASE_URL)
        sources = await repository.sources(lock=True)
    source, blocked = _managed_source(sources, binding)
    if blocked or source is None:
        return
    await _add_missing_mappings(repository, source, models)


async def _add_missing_mappings(
    repository: GrokCatalogRepository, source: ModelSource, models: Sequence[grok.GrokModelInfo]
) -> None:
    changes = grok_mapping_changes(source.models, models)
    await repository.insert_mappings(
        [
            {
                "source_id": source.id,
                "model": GROK_MODEL_ID_PREFIX + info.model,
                "display_name": info.display_name,
                "context_window": info.context_window,
                "max_output_tokens": info.max_output_tokens,
                "supports_tools": info.supports_parallel_tool_calls,
                "raw_metadata_json": json.dumps({GROK_UPSTREAM_MODEL_METADATA_KEY: info.model}),
            }
            for info in changes.additions
        ]
    )


def _setup_status(
    account: ProviderAccount,
    sync: ProviderAccountModelSync | None,
    source_block: GrokSetupStatus | None,
    available: list[str],
    now: datetime,
) -> GrokSetupStatus:
    if account.state != ProviderAccountState.ACTIVE.value:
        return "account_inactive"
    if sync is None or sync.status == "superseded" or account.last_refresh > sync.attempted_at:
        return "not_synced"
    if sync.status == "syncing":
        return "syncing" if now - sync.attempted_at < timedelta(minutes=1) else "setup_failed"
    if sync.status == "catalog_unavailable":
        return "catalog_unavailable"
    if sync.status != "configured":
        return "setup_failed"
    if sync.grant_refreshed_at != account.last_refresh:
        return "not_synced"
    return source_block or ("configured" if available else "review_required")


async def grok_source_setups(session: AsyncSession, accounts: Sequence[ProviderAccount]) -> dict[str, GrokSourceSetup]:
    grok_accounts = {row.account_key: row for row in accounts if row.provider_key == ProviderKey.GROK.value}
    if not grok_accounts:
        return {}
    repository = GrokCatalogRepository(session)
    syncs, models = await repository.observations(list(grok_accounts))
    billing = await repository.billing_observations(list(grok_accounts))
    sources = await repository.sources()
    source, blocked = _managed_source(sources, await repository.binding())
    public: dict[str, list[str]] = defaultdict(list)
    if not blocked and source is not None:
        for model, upstream in grok_streaming_mappings(source):
            public[upstream].append(model.model)
    results: dict[str, GrokSourceSetup] = {}
    now = utcnow()
    for key, row in grok_accounts.items():
        sync = syncs.get(key)
        recovery = grok_recovery(row.state, row.last_refresh, row.access_expires_at, sync, now=now)
        available: list[str] = []
        if recovery is not None:
            status: GrokSetupStatus = "syncing" if recovery.pending else "reauth_required"
        else:
            if row.state == ProviderAccountState.ACTIVE.value and sync and sync.grant_refreshed_at == row.last_refresh:
                available = sorted(name for model in models.get(key, ()) for name in public.get(model, ()))
            status = _setup_status(row, sync, blocked, available, now)
        results[key] = GrokSourceSetup(
            status=status,
            access_recovery=recovery.reason if recovery else None,
            retry_not_before=recovery.retry_not_before if recovery else None,
            source_id=source.id if source is not None else None,
            models=available,
            last_success_at=sync.last_success_at if sync else None,
            billing=_billing_view(billing.get(key)),
        )
    return results


async def _recover_attempt(session: AsyncSession, repository: GrokCatalogRepository, attempt: CatalogAttempt) -> None:
    try:
        await session.rollback()
        await repository.finish(attempt, "setup_failed")
        await session.commit()
    except Exception as exc:
        logger.warning("Grok setup recovery failed exception_type=%s", type(exc).__name__)
        await session.rollback()


async def _discover(
    session: AsyncSession, accounts: ProviderAccountRepository, account: ProviderAccount
) -> list[grok.GrokModelInfo] | Literal["reauth_required", "catalog_unavailable"]:
    try:
        route = await resolve_upstream_route(session, account_id=None, operation="grok_models", scope="service")
        access_token = accounts.decrypt_credentials(account).access_token
        await session.commit()
        models = await grok.list_grok_models(access_token=access_token, route=route, allow_direct_egress=route is None)
        return models or "catalog_unavailable"
    except grok.GrokClientError as exc:
        return "reauth_required" if exc.status_code in {401, 403} else "catalog_unavailable"
    except UpstreamProxyRouteError:
        await session.rollback()
        return "catalog_unavailable"


async def _discover_billing(
    session: AsyncSession, accounts: ProviderAccountRepository, account: ProviderAccount
) -> GrokBillingSnapshot | None:
    try:
        route = await resolve_upstream_route(session, account_id=None, operation="grok_billing", scope="service")
        access_token = accounts.decrypt_credentials(account).access_token
        await session.commit()
        return await get_grok_billing_snapshot(
            access_token=access_token,
            route=route,
            allow_direct_egress=route is None,
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        await session.rollback()
        logger.info("Grok billing discovery failed exception_type=%s", type(exc).__name__)
        return None


async def _publish_billing(
    repository: GrokCatalogRepository, attempt: CatalogAttempt, current: GrokBillingSnapshot
) -> bool:
    previous = _stored_billing((await repository.billing_observations([attempt.account_key])).get(attempt.account_key))
    merged = merge_grok_billing_snapshots(previous, current)
    return await repository.save_billing(
        attempt,
        json.dumps(asdict(merged), ensure_ascii=False, separators=(",", ":")),
        utcnow(),
    )


async def preview_grok_subscription_source(
    session: AsyncSession, accounts: ProviderAccountRepository, account_key: str, source_id: str | None
) -> GrokCatalogPreview | None:
    account = await accounts.get(ProviderKey.GROK, account_key)
    if account is None:
        return None
    if blocked := _account_block(account):
        return GrokCatalogPreview(status=blocked)
    repository = GrokCatalogRepository(session)
    grant = CatalogAttempt.from_account(account)
    try:
        sync = await repository.latest_attempt(account_key)
        sources = await repository.sources()
        binding = await repository.binding()
        choice = source_choice(sources, source_id, sync, binding)
        if isinstance(choice, GrokCatalogPreview):
            return choice
        before = configuration_revision(grant, sync, sources, binding)
        models = await _discover(session, accounts, account)
        if not await repository.grant_is_current(grant):
            return GrokCatalogPreview(status="superseded")
        sync = await repository.latest_attempt(account_key)
        sources = await repository.sources()
        binding = await repository.binding()
        if configuration_revision(grant, sync, sources, binding) != before:
            return GrokCatalogPreview(status="superseded")
        if isinstance(models, str):
            return GrokCatalogPreview(status=models)
        return preview_changes(sources, choice, models, before, binding)
    except Exception as exc:
        logger.warning("Grok preview failed exception_type=%s", type(exc).__name__)
        await session.rollback()
        return GrokCatalogPreview(status="setup_failed")


class GrokPreviewChanged(Exception):
    pass


class GrokApplyFailed(Exception):
    pass


class GrokDiscoveryFailed(Exception):
    def __init__(self, status: Literal["reauth_required", "catalog_unavailable"]) -> None:
        super().__init__(status)
        self.status = status


async def _reviewed_source(
    repository: GrokCatalogRepository, grant: CatalogAttempt, payload: GrokCatalogApplyRequest
) -> tuple[ModelSource | None, str]:
    sync = await repository.latest_attempt(grant.account_key)
    sources = await repository.sources()
    binding = await repository.binding()
    requested = payload.source_id
    if not sources and requested == GROK_MANAGED_SOURCE_ID:
        requested = None
    choice = source_choice(sources, requested, sync, binding)
    if isinstance(choice, GrokCatalogPreview):
        raise GrokPreviewChanged
    configuration = configuration_revision(grant, sync, sources, binding)
    if not payload.revision.startswith(review_stem(configuration, payload.source_id)):
        raise GrokPreviewChanged
    return choice, configuration


async def apply_grok_subscription_source(
    session: AsyncSession, accounts: ProviderAccountRepository, payload: GrokCatalogApplyRequest
) -> GrokSourceSetup | None:
    repository = GrokCatalogRepository(session)
    try:
        account = await accounts.get(ProviderKey.GROK, payload.account_key)
        if account is None:
            return None
        if _account_block(account):
            raise GrokPreviewChanged
        grant = CatalogAttempt.from_account(account)
        await _reviewed_source(repository, grant, payload)
        models = await _discover(session, accounts, account)
        billing = None if isinstance(models, str) else await _discover_billing(session, accounts, account)
        async with session.begin():
            if not await repository.lock_for_apply(grant):
                raise GrokPreviewChanged
            source, configuration = await _reviewed_source(repository, grant, payload)
            if isinstance(models, str):
                if not await repository.begin(grant) or not await repository.finish(grant, models):
                    raise GrokPreviewChanged
            else:
                if preview_revision(configuration, payload.source_id, models) != payload.revision:
                    raise GrokPreviewChanged
                if source is not None and grok_mapping_changes(source.models, models).conflicts:
                    raise GrokPreviewChanged
                if not await repository.begin(grant) or not await repository.finish(
                    grant, "configured", [model.model for model in models]
                ):
                    raise GrokPreviewChanged
                if billing is not None and not await _publish_billing(repository, grant, billing):
                    raise GrokPreviewChanged
                if source is None:
                    await repository.insert_source(GROK_SUBSCRIPTION_SOURCE_BASE_URL)
                    source, blocked = _managed_source(await repository.sources(), None)
                    if source is None or blocked:
                        raise GrokPreviewChanged
                await repository.bind(source.id)
                await _add_missing_mappings(repository, source, models)
                setup = (await grok_source_setups(session, [account]))[payload.account_key]
                if setup.source_id != payload.source_id or setup.status not in {"configured", "review_required"}:
                    raise GrokPreviewChanged
                return setup
        # A current grant rejection is a health observation, never approval to switch owners.
        raise GrokDiscoveryFailed(models)
    except (GrokPreviewChanged, GrokDiscoveryFailed):
        raise
    except Exception as exc:
        logger.warning("Grok confirmation failed exception_type=%s", type(exc).__name__)
        await session.rollback()
        raise GrokApplyFailed from None


async def ensure_grok_subscription_source(
    session: AsyncSession, accounts: ProviderAccountRepository, account_key: str
) -> GrokSourceSetup | None:
    account = await accounts.get(ProviderKey.GROK, account_key)
    if account is None:
        return None
    if _account_block(account):
        return (await grok_source_setups(session, [account]))[account_key]
    return await sync_grok_inventory(session, accounts, account)


async def sync_grok_inventory(
    session: AsyncSession,
    accounts: ProviderAccountRepository,
    account: ProviderAccount,
    *,
    renewal: CatalogAttempt | None = None,
) -> GrokSourceSetup:
    repository = GrokCatalogRepository(session)
    attempt = renewal or CatalogAttempt.from_account(account)
    try:
        if renewal is None:
            if not await repository.begin(attempt):
                await session.rollback()
                return GrokSourceSetup(status="superseded")
            await session.commit()
        elif not await repository.grant_is_current(attempt):
            return GrokSourceSetup(status="superseded")
        models = await _discover(session, accounts, account)
        if isinstance(models, str):
            current = await repository.finish(attempt, models)
        else:
            billing = await _discover_billing(session, accounts, account)
            current = await repository.finish(attempt, "configured", [model.model for model in models])
            if current and billing is not None:
                current = await _publish_billing(repository, attempt, billing)
            if current and renewal is None:
                await _provision(repository, models)
        await session.commit()
        if not current:
            return GrokSourceSetup(status="superseded")
        await session.refresh(account)
        return (await grok_source_setups(session, [account]))[attempt.account_key]
    except asyncio.CancelledError:
        await _recover_attempt(session, repository, attempt)
        raise
    except Exception as exc:
        logger.warning("Grok catalog setup failed exception_type=%s", type(exc).__name__)
        await _recover_attempt(session, repository, attempt)
        return GrokSourceSetup(status="setup_failed")


async def reconcile_stored_grok_accounts() -> dict[str, int]:
    async with get_background_session() as session:
        accounts = ProviderAccountRepository(session, TokenEncryptor())
        stored = await accounts.list(ProviderKey.GROK)
        attempts, _ = await GrokCatalogRepository(session).observations([row.account_key for row in stored])
        pending = [row.account_key for row in stored if row.account_key not in attempts and _account_block(row) is None]

    outcomes: dict[str, int] = defaultdict(int)
    for account_key in pending:
        async with get_background_session() as session:
            setup = await ensure_grok_subscription_source(
                session,
                ProviderAccountRepository(session, TokenEncryptor()),
                account_key,
            )
            outcomes[setup.status if setup is not None else "not_found"] += 1
    if pending:
        logger.info("Grok startup catalog reconciliation accounts=%d outcomes=%s", len(pending), dict(outcomes))
    return dict(outcomes)


class GrokStartupReconciler:
    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._run(), name="grok-startup-reconciliation")

    async def _run(self) -> None:
        try:
            await _get_leader_election().run_if_leader(reconcile_stored_grok_accounts)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Grok startup reconciliation failed exception_type=%s", type(exc).__name__)

    async def stop(self) -> None:
        if self._task is None:
            return
        await stop_task_after_grace(self._task)
        self._task = None


def build_grok_startup_reconciler() -> GrokStartupReconciler:
    return GrokStartupReconciler()
