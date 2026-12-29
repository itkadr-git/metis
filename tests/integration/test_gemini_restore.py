from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from aiohttp import web
from httpx import AsyncClient

from app.core.crypto import TokenEncryptor
from app.core.utils.time import utcnow
from app.db.models import ProviderAccount
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import GEMINI_PROVIDER, ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository, confirmed_provider_models
from app.modules.account_providers.serving import ProviderServingPool, ServingOwner, ServingSelection
from app.modules.backup import service as backup_service
from app.modules.model_sources import gemini_transport
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_catalog import sync_gemini_catalog
from tests.integration.model_source_helpers import stub_source_upstreams
from tests.integration.test_backup_api import RESTORE_URL, _export_document
from tests.integration.test_gemini_transport import _ACCOUNT, _METADATA, _NATIVE, _PROJECT, _code
from tests.unit.test_account_provider_serving import _seed
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_provider_project_grants import _observe

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_IDENTITY = (ProviderKey.GEMINI.value, _ACCOUNT)


async def _metadata() -> tuple[datetime | None, str | None, set[str]]:
    async with SessionLocal() as session:
        row = await session.get(ProviderAccount, _IDENTITY)
        assert row is not None
        models = await confirmed_provider_models(session, ProviderKey.GEMINI, allowed_account_keys={_ACCOUNT})
        return row.access_expires_at, row.provider_project_id, models


@pytest.mark.parametrize("change", ["case", "add", "remove", "omit", "labels"])
async def test_restore_gemini_subject_controls_catalog_and_lease(async_client: AsyncClient, change: str):
    encryptor = TokenEncryptor()
    expiry = utcnow() + timedelta(hours=1)
    original = None if change == "add" else "Google-Owner"
    expected = {"case": "google-owner", "add": "New-Owner", "labels": original}.get(change)
    await _seed(
        SessionLocal, encryptor, GEMINI_PROVIDER, _ACCOUNT, access_expires_at=expiry, provider_project_id=_PROJECT
    )
    async with SessionLocal() as session:
        row = await session.get(ProviderAccount, _IDENTITY)
        assert row is not None
        row.identity_subject = original
        await _observe(session, ProviderAccountRepository(session, encryptor), ProviderKey.GEMINI, _ACCOUNT, _NATIVE)
    pool = ProviderServingPool(SessionLocal, encryptor)
    selection = ServingSelection(upstream_model=_NATIVE, provider_project_id=_PROJECT, exclusive=True)
    old = await pool.acquire(ProviderKey.GEMINI, selection=selection)
    assert old is not None and await pool.lease_is_current(old)
    previous = ServingOwner.from_lease(old)
    document = await _export_document(async_client)
    (item,) = document["provider_accounts"]
    if change == "omit":
        del item["identity_subject"]
    elif change == "labels":
        item.update(email="renamed@example.org", display_name="New label")
    else:
        item["identity_subject"] = expected
    preserved = change == "labels"
    try:
        for _ in range(2):
            response = await async_client.post(RESTORE_URL, json=document)
            assert response.status_code == 200 and response.json()["providerAccountsUpdated"] == 1
            assert await _metadata() == (expiry, _PROJECT, {_NATIVE} if preserved else set())
            assert await pool.lease_is_current(old) is preserved
        async with SessionLocal() as session:
            restored = await session.get(ProviderAccount, _IDENTITY)
            assert restored is not None and restored.identity_subject == expected
            assert restored.last_refresh == old.expected_last_refresh
            assert restored.access_token_encrypted == old.expected_access_token_encrypted
            await _observe(
                session, ProviderAccountRepository(session, encryptor), ProviderKey.GEMINI, _ACCOUNT, _NATIVE
            )
        assert await pool.lease_is_current(old) is preserved
    finally:
        pool.release(old)
    fresh = await pool.acquire(ProviderKey.GEMINI, selection=selection)
    assert fresh is not None
    try:
        assert (ServingOwner.from_lease(fresh) == previous) is preserved
        assert (expected or "Google-Owner") not in repr(fresh)
    finally:
        pool.release(fresh)


@pytest.mark.parametrize("rollback", [False, True])
async def test_legacy_restore_replaces_expiry_and_project(async_client: AsyncClient, monkeypatch, rollback: bool):
    encryptor = TokenEncryptor()
    expiry = utcnow() + timedelta(hours=1)
    await _seed(
        SessionLocal, encryptor, GEMINI_PROVIDER, _ACCOUNT, access_expires_at=expiry, provider_project_id=_PROJECT
    )
    async with SessionLocal() as session:
        await _observe(session, ProviderAccountRepository(session, encryptor), ProviderKey.GEMINI, _ACCOUNT, _NATIVE)
    before = await _metadata()
    assert before == (expiry, _PROJECT, {_NATIVE})
    document = await _export_document(async_client)
    (row,) = document["provider_accounts"]
    del row["access_expires_at"], row["provider_project_id"]
    if rollback:
        observed = []

        async def fail_verification(*args):
            observed.append(await _metadata())
            raise RuntimeError("synthetic verification failure")

        monkeypatch.setattr(backup_service.BackupService, "_verify_restore", fail_verification)
        response = await async_client.post(RESTORE_URL, json=document)
        assert response.status_code == 409 and response.json()["error"]["code"] == "backup_restore_failed"
        assert observed == [(None, None, set())]
        assert await _metadata() == before
    else:
        for _ in range(2):
            response = await async_client.post(RESTORE_URL, json=document)
            assert response.status_code == 200 and response.json()["providerAccountsUpdated"] == 1
            assert await _metadata() == (None, None, set())


@pytest.mark.parametrize("subject", [None, "signed-Google-owner"])
async def test_gemini_transfer_requires_local_catalog(async_client: AsyncClient, session_factory, monkeypatch, subject):
    encryptor = TokenEncryptor()
    expiry = utcnow() + timedelta(hours=1)
    await _seed(
        session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT, access_expires_at=expiry, provider_project_id=_PROJECT
    )
    async with session_factory() as session:
        source_row = await session.get(ProviderAccount, _IDENTITY)
        assert source_row is not None
        source_row.identity_subject = subject
        await _observe(session, ProviderAccountRepository(session, encryptor), ProviderKey.GEMINI, _ACCOUNT, _NATIVE)
        assert await confirmed_provider_models(session, ProviderKey.GEMINI) == {_NATIVE}
    with monkeypatch.context() as source:
        source.setattr(backup_service, "SessionLocal", session_factory)
        document = await _export_document(async_client)

    restored = await async_client.post(RESTORE_URL, json=document)
    assert restored.status_code == 200 and restored.json()["providerAccountsCreated"] == 1
    assert await _metadata() == (expiry, _PROJECT, set())
    pool = ProviderServingPool(SessionLocal, encryptor)
    selection = ServingSelection(upstream_model=_NATIVE, provider_project_id=_PROJECT, exclusive=True)
    assert await pool.acquire(ProviderKey.GEMINI, selection=selection) is None
    async with SessionLocal() as session:
        row = await session.get(ProviderAccount, _IDENTITY)
        assert row is not None
        assert row.identity_subject == subject
        owner = ServingOwner.from_grant(
            *_IDENTITY, row.last_refresh, row.access_token_encrypted, _PROJECT, identity_subject=row.identity_subject
        )

    approved = None
    calls = []

    async def approval(selected: ServingOwner) -> str | None:
        assert selected == owner
        return approved

    async def catalog(request: web.Request) -> web.Response:
        calls.append((request.method, request.path))
        assert request.headers["x-goog-user-project"] == _PROJECT
        return web.json_response({"models": [_METADATA]})

    async def refresh():
        return await sync_gemini_catalog(
            owner,
            pool=pool,
            session_factory=SessionLocal,
            resolve_approved_project=approval,
            route=None,
            allow_direct_egress=True,
        )

    async with stub_source_upstreams() as start:
        monkeypatch.setattr(gemini_transport, "_MODELS", f"{await start(catalog)}/models")
        with pytest.raises(ModelSourceForwardingError) as denied:
            await refresh()
        assert _code(denied.value) == "gemini_api_not_approved" and not calls
        approved = _PROJECT
        assert await refresh() == (_NATIVE,)
        assert calls == [("GET", "/v1/models")]
    repeated = await async_client.post(RESTORE_URL, json=document)
    assert repeated.status_code == 200 and repeated.json()["providerAccountsUpdated"] == 1
    assert await _metadata() == (expiry, _PROJECT, {_NATIVE})
    lease = await pool.acquire(ProviderKey.GEMINI, selection=selection)
    assert lease is not None
    try:
        assert ServingOwner.from_lease(lease) == owner
        expired = utcnow() - timedelta(hours=1)
        document["provider_accounts"][0]["access_expires_at"] = expired.isoformat()
        replaced = await async_client.post(RESTORE_URL, json=document)
        assert replaced.status_code == 200 and replaced.json()["providerAccountsUpdated"] == 1
        assert await _metadata() == (expired, _PROJECT, set())
        assert not await pool.lease_is_current(lease)
    finally:
        pool.release(lease)
    assert await pool.acquire(ProviderKey.GEMINI, selection=selection) is None
