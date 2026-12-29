from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils.time import utcnow
from app.db.models import ProviderAccountModelSync
from app.modules.account_providers.catalog_repository import ProviderCatalogRepository, replace_capabilities
from app.modules.account_providers.descriptors import ANTIGRAVITY_PROVIDER, GEMINI_PROVIDER, GROK_PROVIDER, ProviderKey
from app.modules.account_providers.errors import AccountProviderError
from app.modules.account_providers.repository import ProviderAccountRepository, confirmed_provider_models
from app.modules.account_providers.serving import ServingOwner, ServingPreference, ServingSelection
from app.modules.account_providers.states import ProviderAccountState
from app.modules.model_sources.grok_catalog_repository import CatalogAttempt, GrokCatalogRepository
from tests.unit.test_account_provider_serving import _pool, _seed, _state_of, _stored_ciphertext
from tests.unit.test_account_provider_serving import clock as clock
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory

pytestmark = pytest.mark.unit
_ACCOUNT = "test-user"
_MODEL = "test-model"
_GEMINI = ProviderKey.GEMINI


async def _observe(
    session: AsyncSession, repo: ProviderAccountRepository, provider: ProviderKey, account: str, model: str
) -> None:
    row = await repo.get(provider, account)
    assert row is not None
    await session.merge(
        ProviderAccountModelSync(
            provider_key=provider.value,
            account_key=account,
            attempt_id="observed",
            attempted_at=utcnow(),
            last_success_at=utcnow(),
            grant_refreshed_at=row.last_refresh,
            status="configured",
        )
    )
    await replace_capabilities(session, provider, account, [model])
    await session.commit()


async def test_first_project_revokes_unscoped_model_until_reconfirmed(session_factory, encryptor, clock):
    for provider in (GEMINI_PROVIDER, ANTIGRAVITY_PROVIDER):
        await _seed(session_factory, encryptor, provider, _ACCOUNT)
    pool = _pool(session_factory, encryptor, clock)
    selection = ServingSelection(upstream_model=_MODEL, exclusive=True)
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        for provider in (GEMINI_PROVIDER, ANTIGRAVITY_PROVIDER):
            await _observe(session, repo, provider.key, _ACCOUNT, _MODEL)
        old = await pool.acquire(_GEMINI, selection=selection)
        assert old is not None and await pool.lease_is_current(old)

        async def stamp() -> bool:
            return await repo.set_provider_project_id_if_unchanged(
                _GEMINI,
                _ACCOUNT,
                expected_access_token_encrypted=old.expected_access_token_encrypted,
                provider_project_id="first",
            )

        assert await stamp()
        assert not await pool.lease_is_current(old)
        pool.release(old)
        assert not await confirmed_provider_models(session, _GEMINI)
        assert await confirmed_provider_models(session, ProviderKey.ANTIGRAVITY) == {_MODEL}
        assert await pool.acquire(_GEMINI, selection=selection) is None
        await _observe(session, repo, _GEMINI, _ACCOUNT, _MODEL)
        assert await stamp()
        assert await confirmed_provider_models(session, _GEMINI) == {_MODEL}
        fresh = await pool.acquire(_GEMINI, selection=selection)
        assert fresh is not None and fresh.provider_project_id == "first"
        pool.release(fresh)


@pytest.mark.parametrize("change", ["project", "subject"])
@pytest.mark.parametrize("operation", ["validate", "owner", "rotate", "reject"])
async def test_grant_change_blocks_stale_lease_without_model(session_factory, encryptor, clock, operation, change):
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT)
    pool = _pool(session_factory, encryptor, clock)
    old = await pool.acquire(_GEMINI)
    assert old is not None
    owner = ServingOwner.from_lease(old)
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        if change == "subject":
            row = await repo.get(_GEMINI, _ACCOUNT)
            assert row is not None
            row.identity_subject = "different-owner"
            await session.commit()
        else:
            assert await repo.set_provider_project_id_if_unchanged(
                _GEMINI,
                _ACCOUNT,
                expected_access_token_encrypted=old.expected_access_token_encrypted,
                provider_project_id="B",
            )
    if operation == "validate":
        assert not await pool.lease_is_current(old)
    elif operation == "owner":
        assert await pool.acquire(_GEMINI, selection=ServingSelection(required_owner=owner)) is None
    elif operation == "rotate":
        assert (
            await pool.persist_rotation(
                old, access_token="stale", refresh_token=None, access_expires_at=clock.now() + timedelta(hours=1)
            )
            is None
        )
    else:
        assert not await pool.report_auth_rejected(old)
    assert await _state_of(session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT) is ProviderAccountState.ACTIVE
    assert (
        await _stored_ciphertext(session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT)
        == old.expected_access_token_encrypted
    )


@pytest.mark.parametrize("new_project", [None, "second", "first"])
async def test_reimport_clears_previous_inventory_even_with_equal_timestamp(session_factory, encryptor, new_project):
    refreshed = utcnow()
    await _seed(
        session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT, last_refresh=refreshed, provider_project_id="first"
    )
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        await _observe(session, repo, _GEMINI, _ACCOUNT, _MODEL)
        assert await confirmed_provider_models(session, _GEMINI) == {_MODEL}
    await _seed(
        session_factory,
        encryptor,
        GEMINI_PROVIDER,
        _ACCOUNT,
        last_refresh=refreshed,
        provider_project_id=new_project,
        access="replacement-grant",
    )
    async with session_factory() as session:
        assert not await confirmed_provider_models(session, _GEMINI)


async def test_rotation_with_same_stamp_retires_gemini_model_proof(session_factory, encryptor, clock, monkeypatch):
    from app.modules.account_providers import repository

    stamp = utcnow()
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT, last_refresh=stamp, provider_project_id="first")
    async with session_factory() as session:
        await _observe(session, ProviderAccountRepository(session, encryptor), _GEMINI, _ACCOUNT, _MODEL)
    pool = _pool(session_factory, encryptor, clock)
    selection = ServingSelection(upstream_model=_MODEL, provider_project_id="first", exclusive=True)
    lease = await pool.acquire(_GEMINI, selection=selection)
    assert lease is not None
    monkeypatch.setattr(repository, "utcnow", lambda: stamp)
    rotated = await pool.persist_rotation(
        lease, access_token="replacement-grant", refresh_token=None, access_expires_at=stamp + timedelta(hours=1)
    )
    assert rotated is not None and rotated.expected_last_refresh == stamp
    assert not await pool.lease_is_current(rotated)
    pool.release(rotated)
    assert await pool.acquire(_GEMINI, selection=selection) is None


async def test_project_stamp_checks_predecessor_and_keeps_winner(session_factory, encryptor, clock):
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT, provider_project_id="first")
    pool = _pool(session_factory, encryptor, clock)
    old = await pool.acquire(_GEMINI)
    assert old is not None
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        await _observe(session, repo, _GEMINI, _ACCOUNT, _MODEL)

        async def change(target: str) -> bool:
            return await repo.set_provider_project_id_if_unchanged(
                _GEMINI,
                _ACCOUNT,
                expected_access_token_encrypted=old.expected_access_token_encrypted,
                expected_provider_project_id=old.provider_project_id,
                provider_project_id=target,
            )

        with pytest.raises(AccountProviderError, match="project must be non-empty"):
            await change("  ")
        assert await confirmed_provider_models(session, _GEMINI) == {_MODEL}
        assert await change("winner")
        assert not await confirmed_provider_models(session, _GEMINI)
        await _observe(session, repo, _GEMINI, _ACCOUNT, _MODEL)
        assert await change("winner")
        assert not await change("late")
        assert await confirmed_provider_models(session, _GEMINI) == {_MODEL}
    assert not await pool.lease_is_current(old)
    assert await pool.acquire(_GEMINI, selection=ServingSelection(required_owner=ServingOwner.from_lease(old))) is None
    current = await pool.acquire(_GEMINI)
    assert current is not None and current.provider_project_id == "winner"
    assert current.expected_last_refresh == old.expected_last_refresh
    assert current.expected_access_token_encrypted == old.expected_access_token_encrypted
    assert await pool.lease_is_current(current)
    pinned = await pool.acquire(_GEMINI, selection=ServingSelection(required_owner=ServingOwner.from_lease(current)))
    assert pinned is not None and pinned.provider_project_id == "winner"


async def test_project_intersects_model_account_and_preference_scope(session_factory, encryptor, clock):
    pool = _pool(session_factory, encryptor, clock)
    for key, project, model in (("a", "one", "alpha"), ("b", "two", "beta"), ("c", None, "legacy")):
        await _seed(session_factory, encryptor, GEMINI_PROVIDER, key, provider_project_id=project)
        async with session_factory() as session:
            await _observe(session, ProviderAccountRepository(session, encryptor), _GEMINI, key, model)
    preference = ServingPreference(b"same-dialog", 90)
    for project, expected in (("one", {"alpha"}), ("two", {"beta"}), (" ", set()), ("", set()), ("absent", set())):
        selection = ServingSelection(provider_project_id=project, exclusive=True, preference=preference)
        async with session_factory() as session:
            assert await confirmed_provider_models(session, _GEMINI, provider_project_id=project) == expected
        lease = await pool.acquire(_GEMINI, selection=selection)
        if not expected:
            assert lease is None
            continue
        assert lease is not None and lease.provider_project_id == project
        assert f"'{project}'" not in repr(selection) and f"'{project}'" not in repr(lease)
        pool.report_success(lease)
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "other", provider_project_id="one")
    returning = await pool.acquire(
        _GEMINI, selection=ServingSelection(provider_project_id="one", exclusive=True, preference=preference)
    )
    assert returning is not None and returning.account_key == "a"
    pool.release(returning)
    async with session_factory() as session:
        assert not await confirmed_provider_models(
            session, _GEMINI, provider_project_id="one", allowed_account_keys={"b"}
        )
    for selection in (
        ServingSelection(provider_project_id="one", upstream_model="beta"),
        ServingSelection(provider_project_id="one", allowed_account_keys=frozenset({"b"})),
    ):
        assert await pool.acquire(_GEMINI, selection=selection) is None


async def test_gemini_rotation_keeps_subject_guard(session_factory, encryptor, clock):
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT, provider_project_id="first")
    async with session_factory() as session:
        row = await ProviderAccountRepository(session, encryptor).get(_GEMINI, _ACCOUNT)
        assert row is not None
        row.identity_subject = "same-owner"
        await session.commit()
    pool = _pool(session_factory, encryptor, clock)
    lease = await pool.acquire(_GEMINI, selection=ServingSelection(exclusive=True))
    assert lease is not None
    renewed = await pool.persist_rotation(
        lease, access_token="renewed", refresh_token=None, access_expires_at=clock.now() + timedelta(hours=1)
    )
    assert renewed is not None and await pool.lease_is_current(renewed)
    assert ServingOwner.from_lease(renewed).identity_subject == "same-owner"
    assert "same-owner" not in repr(renewed)
    assert await pool.report_auth_rejected(renewed)
    assert (
        await _state_of(session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT) is ProviderAccountState.REAUTH_REQUIRED
    )


async def test_gemini_subject_guards_catalog_publication_and_project_stamp(session_factory, encryptor):
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, _ACCOUNT, provider_project_id="first")
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        row = await repo.get(_GEMINI, _ACCOUNT)
        assert row is not None
        row.identity_subject = "Initial-Subject"
        await session.commit()
        pending = CatalogAttempt.from_account(row)
        assert "Initial-Subject" not in repr(pending)
        catalog = ProviderCatalogRepository(session, _GEMINI)
        assert await catalog.begin(pending)
        await session.commit()
        row.identity_subject = "initial-subject"
        await session.commit()
        assert not await catalog.grant_is_current(pending)
        assert not await catalog.finish(pending, "configured", [_MODEL])
        assert not await catalog.begin(pending)
        await session.commit()
        assert not await confirmed_provider_models(session, _GEMINI)

        async def stamp(subject: str | None) -> bool:
            return await repo.set_provider_project_id_if_unchanged(
                _GEMINI,
                _ACCOUNT,
                expected_access_token_encrypted=pending.ciphertext,
                expected_provider_project_id="first",
                provider_project_id="second",
                expected_identity_subject=subject,
            )

        assert not await stamp(None)
        assert not await stamp("Initial-Subject")
        assert await stamp("initial-subject")
        assert not await stamp("Initial-Subject")
        assert await stamp("initial-subject")


async def test_project_change_supersedes_pending_catalog_observation(session_factory, encryptor):
    await _seed(session_factory, encryptor, GROK_PROVIDER, _ACCOUNT)
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        row = await repo.get(ProviderKey.GROK, _ACCOUNT)
        assert row is not None
        catalog = GrokCatalogRepository(session)
        pending = CatalogAttempt(_ACCOUNT, row.last_refresh, row.access_token_encrypted)
        assert await catalog.begin(pending)
        await session.commit()
        assert await repo.set_provider_project_id_if_unchanged(
            ProviderKey.GROK, _ACCOUNT, expected_access_token_encrypted=pending.ciphertext, provider_project_id="first"
        )
        assert not await catalog.finish(pending, "configured", [_MODEL])
        assert not await catalog.begin(pending)
        assert not await confirmed_provider_models(session, ProviderKey.GROK)
