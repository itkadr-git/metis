from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import delete

from app.core.auth.dashboard_access import PRESET_ROLE_IDS, PresetRoleSlug
from app.core.crypto import TokenEncryptor
from app.db.models import DashboardUser, ProviderAccount
from app.db.session import SessionLocal
from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.registry import DEFAULT_REGISTRY
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.states import ProviderAccountState

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _user(user_id: str) -> None:
    async with SessionLocal() as db, db.begin():
        db.add(DashboardUser(id=user_id, username=user_id, role_id=PRESET_ROLE_IDS[PresetRoleSlug.ADMIN]))


def _snapshot(account_key: str) -> ProviderAccountSnapshot:
    return ProviderAccountSnapshot(
        provider=DEFAULT_REGISTRY.get(ProviderKey.GITHUB_COPILOT),
        account_key=account_key,
        state=ProviderAccountState.ACTIVE,
    )


async def test_owner_scopes_lookup_survives_refresh_and_backup_round_trip(async_client: AsyncClient):
    await _user("user-a")
    await _user("user-b")
    snapshot = _snapshot("copilot-account-a")
    async with SessionLocal() as db:
        repository = ProviderAccountRepository(db, TokenEncryptor())
        await repository.upsert(snapshot, access_token="synthetic-first", owner_user_id="user-a")
        await repository.upsert(snapshot, access_token="synthetic-rotated")

        owned = await repository.get_for_owner(ProviderKey.GITHUB_COPILOT, snapshot.account_key, "user-a")
        assert owned is not None and owned.owner_user_id == "user-a"
        assert repository.decrypt_credentials(owned).access_token == "synthetic-rotated"
        assert await repository.get_for_owner(ProviderKey.GITHUB_COPILOT, snapshot.account_key, "user-b") is None
        assert await repository.get_for_owner(ProviderKey.GITHUB_COPILOT, snapshot.account_key, "missing") is None

    exported = await async_client.get("/api/backup/export")
    assert exported.status_code == 200, exported.text
    document = exported.json()
    (row,) = document["provider_accounts"]
    assert row["owner_user_id"] == "user-a"

    restored = await async_client.post("/api/backup/restore", json=document)
    assert restored.status_code == 200, restored.text
    async with SessionLocal() as db:
        repository = ProviderAccountRepository(db, TokenEncryptor())
        assert await repository.get_for_owner(ProviderKey.GITHUB_COPILOT, snapshot.account_key, "user-a") is not None

    del row["owner_user_id"]
    legacy = await async_client.post("/api/backup/restore", json=document)
    assert legacy.status_code == 200, legacy.text
    async with SessionLocal() as db:
        account = await db.get(ProviderAccount, (ProviderKey.GITHUB_COPILOT.value, snapshot.account_key))
        assert account is not None and account.owner_user_id is None


async def test_deleting_dashboard_user_detaches_owner_without_deleting_account():
    await _user("delete-owner-a")
    snapshot = _snapshot("copilot-account-delete")
    async with SessionLocal() as db:
        await ProviderAccountRepository(db, TokenEncryptor()).upsert(
            snapshot,
            access_token="synthetic-access",
            owner_user_id="delete-owner-a",
        )

    async with SessionLocal() as db, db.begin():
        await db.execute(delete(DashboardUser).where(DashboardUser.id == "delete-owner-a"))

    async with SessionLocal() as db:
        account = await db.get(ProviderAccount, (ProviderKey.GITHUB_COPILOT.value, snapshot.account_key))
        assert account is not None and account.owner_user_id is None
        assert account.access_token_encrypted


async def test_backup_restore_detaches_owner_missing_on_target(async_client: AsyncClient):
    await _user("restore-owner-a")
    snapshot = _snapshot("copilot-account-restore")
    async with SessionLocal() as db:
        await ProviderAccountRepository(db, TokenEncryptor()).upsert(
            snapshot,
            access_token="synthetic-access",
            owner_user_id="restore-owner-a",
        )
    exported = await async_client.get("/api/backup/export")
    assert exported.status_code == 200, exported.text
    document = exported.json()

    async with SessionLocal() as db, db.begin():
        await db.execute(delete(DashboardUser).where(DashboardUser.id == "restore-owner-a"))
    restored = await async_client.post("/api/backup/restore", json=document)

    assert restored.status_code == 200, restored.text
    async with SessionLocal() as db:
        account = await db.get(ProviderAccount, (ProviderKey.GITHUB_COPILOT.value, snapshot.account_key))
        assert account is not None and account.owner_user_id is None
