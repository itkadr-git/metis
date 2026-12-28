from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from uuid import uuid4

from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils.time import utcnow
from app.db.models import ProviderAccountModelCapability as Capability
from app.db.models import ProviderAccountModelSync as Sync
from app.modules.account_providers.descriptors import ProviderKey


async def invalidate_project_inventory(session: AsyncSession, provider_key: str, account_key: str) -> None:
    await session.execute(
        update(Sync)
        .where(Sync.provider_key == provider_key, Sync.account_key == account_key)
        .values(status="superseded", grant_refreshed_at=None, last_success_at=None)
        .execution_options(synchronize_session="fetch")
    )


async def replace_capabilities(
    session: AsyncSession, provider: ProviderKey, account_key: str, models: Sequence[str]
) -> None:
    await session.execute(
        delete(Capability).where(Capability.provider_key == provider.value, Capability.account_key == account_key)
    )
    await session.execute(
        insert(Capability),
        [{"provider_key": provider.value, "account_key": account_key, "upstream_model": model} for model in models],
    )


async def model_observations(
    session: AsyncSession, provider: ProviderKey, account_keys: Sequence[str]
) -> tuple[dict[str, Sync], dict[str, set[str]]]:
    attempts = await session.scalars(
        select(Sync)
        .where(Sync.provider_key == provider.value, Sync.account_key.in_(account_keys))
        .execution_options(populate_existing=True)
    )
    rows = await session.execute(
        select(Capability.account_key, Capability.upstream_model).where(
            Capability.provider_key == provider.value, Capability.account_key.in_(account_keys)
        )
    )
    models: dict[str, set[str]] = defaultdict(set)
    for key, model in rows:
        models[key].add(model)
    return {row.account_key: row for row in attempts}, models


async def record_cursor_inventory(
    session: AsyncSession, account_key: str, last_refresh: datetime, models: tuple[str, ...]
) -> Sync:
    provider = ProviderKey.CURSOR
    sync = await session.get(Sync, (provider.value, account_key), populate_existing=True)
    if sync is None:
        sync = Sync(provider_key=provider.value, account_key=account_key)
        session.add(sync)
    sync.attempt_id = uuid4().hex
    sync.attempted_at = sync.last_success_at = utcnow()
    sync.grant_refreshed_at = last_refresh
    sync.status = "configured"
    await replace_capabilities(session, provider, account_key, models)
    return sync
