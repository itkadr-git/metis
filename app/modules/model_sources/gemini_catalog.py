"""Refresh one Gemini API account's project inventory without opening a generation request."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import REAL_SCHEDULER, Scheduler
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.shared_future import _await_cleanup_deferring_cancellation
from app.modules.account_providers.catalog_repository import CatalogAttempt, ProviderCatalogRepository
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.serving import ProviderServingPool, ServingOwner
from app.modules.model_sources.forwarding import SOURCE_CONNECT_DEADLINE_SECONDS, ModelSourceForwardingError
from app.modules.model_sources.gemini_transport import (
    GEMINI_ACCESS_CHANGED,
    GEMINI_API_NOT_APPROVED,
    GEMINI_LOOKUP_UNAVAILABLE,
    acquire_gemini_lease,
    fetch_gemini_models,
    gemini_error,
    gemini_project,
)

type ProjectApproval = Callable[[ServingOwner], Awaitable[str | None]]


def _failure_status(error: ModelSourceForwardingError) -> str:
    detail = error.payload.get("error")
    code = detail.get("code") if isinstance(detail, dict) else None
    if code == "gemini_grant_rejected":
        return "reauth_required" if error.upstream_status_code in (200, 401) else "invalid_grant"
    if code == "gemini_project_denied":
        return "project_denied"
    if code in ("gemini_api_not_approved", "gemini_access_changed"):
        return "superseded"
    return "catalog_unavailable"


async def approved_gemini_project(
    owner: ServingOwner, resolve_approved_project: ProjectApproval, scheduler: Scheduler
) -> str:
    project = gemini_project(owner)
    try:
        async with scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
            approved = await resolve_approved_project(owner)
    except Exception:
        raise gemini_error(GEMINI_LOOKUP_UNAVAILABLE) from None
    if approved != project:
        raise gemini_error(GEMINI_API_NOT_APPROVED)
    return project


async def sync_gemini_catalog(
    owner: ServingOwner,
    *,
    pool: ProviderServingPool,
    session_factory: Callable[[], AsyncSession],
    resolve_approved_project: ProjectApproval,
    route: ResolvedUpstreamRoute | None,
    allow_direct_egress: bool = False,
    verify_publication: Callable[[AsyncSession], Awaitable[None]] | None = None,
    scheduler: Scheduler = REAL_SCHEDULER,
) -> tuple[str, ...]:
    project = await approved_gemini_project(owner, resolve_approved_project, scheduler)
    lease = await acquire_gemini_lease(pool, owner, model=None, scheduler=scheduler)
    attempt = CatalogAttempt(
        lease.account_key,
        lease.expected_last_refresh,
        lease.expected_access_token_encrypted,
        provider_project_id=project,
        identity_subject=lease.expected_identity_subject,
    )

    async def verify() -> None:
        await approved_gemini_project(owner, resolve_approved_project, scheduler)
        try:
            async with scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
                current = await pool.lease_is_current(lease)
                async with session_factory() as session:
                    repo = ProviderCatalogRepository(session, ProviderKey.GEMINI)
                    sync = await repo.latest_attempt(lease.account_key)
                    pending = sync is not None and sync.status == "syncing" and sync.attempt_id == attempt.attempt_id
        except Exception:
            raise gemini_error(GEMINI_LOOKUP_UNAVAILABLE) from None
        if not current or not pending or ServingOwner.from_lease(lease) != owner:
            raise gemini_error(GEMINI_ACCESS_CHANGED)

    async def write(status: str, models: tuple[str, ...] | None = None) -> bool:
        if status in ("reauth_required", "project_denied"):
            try:
                await approved_gemini_project(owner, resolve_approved_project, scheduler)
            except ModelSourceForwardingError:
                status = "superseded"
        try:
            async with scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS):
                async with session_factory() as session, session.begin():
                    repo = ProviderCatalogRepository(session, ProviderKey.GEMINI)
                    if status == "syncing":
                        return await repo.begin(attempt)
                    applied = await repo.finish(attempt, status, models)
                    if (
                        applied
                        and verify_publication
                        and (models is not None or status in ("reauth_required", "project_denied"))
                    ):
                        await verify_publication(session)
                    return applied
        except ModelSourceForwardingError:
            raise
        except Exception:
            raise gemini_error(GEMINI_LOOKUP_UNAVAILABLE) from None

    async def finish_failure(status: str) -> None:
        try:
            await write(status)
        except ModelSourceForwardingError:
            if status in ("reauth_required", "project_denied") and verify_publication is not None:
                # The refusal transaction rolled back; close only this still-pending attempt.
                await write("superseded")
            raise

    try:
        if not await write("syncing"):
            raise gemini_error(GEMINI_ACCESS_CHANGED)
        models = await fetch_gemini_models(
            project=gemini_project(ServingOwner.from_lease(lease)),
            access_token=lease.credentials.access_token,
            verify=verify,
            route=route,
            allow_direct_egress=allow_direct_egress,
            scheduler=scheduler,
        )
        await verify()
        if not await write("configured" if models else "empty", models):
            raise gemini_error(GEMINI_ACCESS_CHANGED)
        return models
    except (asyncio.CancelledError, ModelSourceForwardingError) as exc:
        status = "cancelled" if isinstance(exc, asyncio.CancelledError) else _failure_status(exc)
        try:
            cancellation = await _await_cleanup_deferring_cancellation(finish_failure(status), scheduler=scheduler)
        except ModelSourceForwardingError:
            if isinstance(exc, asyncio.CancelledError):
                raise exc from None
            raise
        if cancellation is not None:
            raise cancellation
        raise
    finally:
        pool.release(lease)
