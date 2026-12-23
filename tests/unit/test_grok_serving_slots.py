from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import TokenEncryptor
from app.modules.account_providers.descriptors import GEMINI_PROVIDER, GROK_PROVIDER
from app.modules.account_providers.serving import (
    ProviderServingPool,
    ServingAccountsBusy,
    ServingFailureKind,
    ServingLease,
    ServingSelection,
)
from app.modules.account_providers.states import ProviderAccountState
from tests.unit.test_account_provider_serving import _FakeClock as FakeClock
from tests.unit.test_account_provider_serving import _pool as make_pool
from tests.unit.test_account_provider_serving import _seed as seed_account
from tests.unit.test_account_provider_serving import _state_of as account_state
from tests.unit.test_account_provider_serving import clock as clock
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory

pytestmark = pytest.mark.unit

EXCLUSIVE = ServingSelection(exclusive=True)
ACCOUNT = "slot-account"


@pytest.fixture
async def pool(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: FakeClock
) -> ProviderServingPool:
    await seed_account(session_factory, encryptor, GROK_PROVIDER, ACCOUNT)
    return make_pool(session_factory, encryptor, clock)


async def acquire_grok(pool: ProviderServingPool) -> ServingLease:
    lease = await pool.acquire(GROK_PROVIDER, selection=EXCLUSIVE)
    assert lease is not None
    return lease


async def test_concurrent_acquires_claim_each_free_account_once(
    pool: ProviderServingPool, session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    for key in ("second", "third"):
        await seed_account(session_factory, encryptor, GROK_PROVIDER, key)

    results = await asyncio.gather(
        *(pool.acquire(GROK_PROVIDER, selection=EXCLUSIVE) for _ in range(6)), return_exceptions=True
    )

    leases = [result for result in results if isinstance(result, ServingLease)]
    assert len(leases) == 3
    assert {lease.account_key for lease in leases} == {ACCOUNT, "second", "third"}
    assert sum(isinstance(result, ServingAccountsBusy) for result in results) == 3

    pool.release(leases[0])
    replacement = await acquire_grok(pool)
    assert replacement.identity == leases[0].identity
    with pytest.raises(ServingAccountsBusy):
        await pool.acquire(GROK_PROVIDER, selection=EXCLUSIVE)


async def test_repeated_release_cannot_free_a_new_lease(pool: ProviderServingPool) -> None:
    old = await acquire_grok(pool)
    pool.release(old)
    current = await acquire_grok(pool)
    assert current.identity == old.identity

    pool.release(old)

    with pytest.raises(ServingAccountsBusy):
        await pool.acquire(GROK_PROVIDER, selection=EXCLUSIVE)
    pool.release(current)
    assert (await acquire_grok(pool)).identity == current.identity


async def test_cancel_during_session_exit_leaves_account_available(
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed_account(session_factory, encryptor, GROK_PROVIDER, ACCOUNT)
    pool = make_pool(session_factory, encryptor, clock)
    exiting = asyncio.Event()
    original_exit = AsyncSession.__aexit__

    async def stalled_exit(session: AsyncSession, *args: Any) -> None:
        await original_exit(session, *args)
        exiting.set()
        await asyncio.Event().wait()

    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        with monkeypatch.context() as checks:
            checks.setattr(AsyncSession, "__aexit__", stalled_exit)
            pending = group.create_task(pool.acquire(GROK_PROVIDER, selection=EXCLUSIVE))
            await exiting.wait()
            pending.cancel()
    assert pending.cancelled()
    recovered = await acquire_grok(pool)
    assert recovered.account_key == ACCOUNT
    pool.release(recovered)


@pytest.mark.parametrize("change", ["replacement", "expired"])
async def test_final_read_cannot_outlive_a_local_claim_or_expiry(
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    await seed_account(
        session_factory, encryptor, GROK_PROVIDER, ACCOUNT, access_expires_at=clock.now() + timedelta(seconds=1)
    )
    pool = make_pool(session_factory, encryptor, clock)
    selected = await acquire_grok(pool)
    assert await pool.lease_is_current(selected)
    exiting, resume = asyncio.Event(), asyncio.Event()
    original_exit = AsyncSession.__aexit__

    async def hold_exit(session: AsyncSession, *args: Any) -> None:
        await original_exit(session, *args)
        if not exiting.is_set():
            exiting.set()
            await resume.wait()

    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        monkeypatch.setattr(AsyncSession, "__aexit__", hold_exit)
        pending = group.create_task(pool.lease_is_current(selected))
        await exiting.wait()
        if change == "replacement":
            pool.release(selected)
            replacement = await acquire_grok(pool)
            assert await pool.lease_is_current(replacement)
        else:
            clock.advance(1)
        resume.set()
    assert pending.result() is False
    pool.release(selected)
    if change == "replacement":
        with pytest.raises(ServingAccountsBusy):
            await acquire_grok(pool)
    else:
        assert await pool.acquire(GROK_PROVIDER, selection=EXCLUSIVE) is None


async def test_success_makes_account_immediately_available(pool: ProviderServingPool) -> None:
    lease = await acquire_grok(pool)
    pool.report_success(lease)
    assert (await acquire_grok(pool)).identity == lease.identity


async def test_failure_frees_slot_but_account_must_finish_cooldown(pool: ProviderServingPool, clock: FakeClock) -> None:
    lease = await acquire_grok(pool)
    delay = pool.report_failure(lease, ServingFailureKind.TRANSIENT)

    assert await pool.acquire(GROK_PROVIDER, selection=EXCLUSIVE) is None
    clock.advance(delay.total_seconds() - 1)
    assert await pool.acquire(GROK_PROVIDER, selection=EXCLUSIVE) is None
    clock.advance(1)
    assert (await acquire_grok(pool)).identity == lease.identity


async def test_expired_and_inactive_accounts_are_not_eligible(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: FakeClock
) -> None:
    await seed_account(
        session_factory,
        encryptor,
        GROK_PROVIDER,
        "expired",
        access_expires_at=clock.now() - timedelta(seconds=1),
    )
    await seed_account(session_factory, encryptor, GROK_PROVIDER, "paused", ProviderAccountState.PAUSED)
    pool = make_pool(session_factory, encryptor, clock)

    assert await pool.acquire(GROK_PROVIDER, selection=EXCLUSIVE) is None


async def test_slot_identity_includes_provider(
    pool: ProviderServingPool, session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    await seed_account(session_factory, encryptor, GEMINI_PROVIDER, ACCOUNT)
    grok = await acquire_grok(pool)
    gemini = await pool.acquire(GEMINI_PROVIDER, selection=EXCLUSIVE)

    assert gemini is not None
    assert gemini.identity == (GEMINI_PROVIDER.key.value, grok.account_key)
    pool.release(gemini)
    with pytest.raises(ServingAccountsBusy):
        await pool.acquire(GROK_PROVIDER, selection=EXCLUSIVE)


async def test_auth_rejection_persists_state_and_frees_slot(
    pool: ProviderServingPool, session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    lease = await acquire_grok(pool)

    assert await pool.report_auth_rejected(lease)
    assert (
        await account_state(session_factory, encryptor, GROK_PROVIDER, ACCOUNT) is ProviderAccountState.REAUTH_REQUIRED
    )
    assert await pool.acquire(GROK_PROVIDER, selection=EXCLUSIVE) is None

    await seed_account(session_factory, encryptor, GROK_PROVIDER, ACCOUNT)
    assert (await acquire_grok(pool)).identity == lease.identity


async def test_auth_rejection_write_error_still_frees_slot(
    pool: ProviderServingPool, session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    lease = await acquire_grok(pool)
    async with session_factory() as session:
        await session.execute(
            text(
                "CREATE TRIGGER reject_state_write BEFORE UPDATE OF state ON provider_accounts "
                "BEGIN SELECT RAISE(ABORT, 'test state write failed'); END"
            )
        )
        await session.commit()

    with pytest.raises(IntegrityError, match="test state write failed"):
        await pool.report_auth_rejected(lease)

    assert await account_state(session_factory, encryptor, GROK_PROVIDER, ACCOUNT) is ProviderAccountState.ACTIVE
    assert (await acquire_grok(pool)).identity == lease.identity


async def test_rotation_retains_slot_until_updated_lease_settles(pool: ProviderServingPool, clock: FakeClock) -> None:
    lease = await acquire_grok(pool)
    rotated = await pool.persist_rotation(
        lease,
        access_token="rotated-test-access",
        refresh_token=None,
        access_expires_at=clock.now() + timedelta(days=1),
    )

    assert rotated is not None
    assert rotated.identity == lease.identity
    assert not await pool.lease_is_current(lease)
    assert await pool.lease_is_current(rotated)
    pool.release(lease)
    assert pool.report_failure(lease, ServingFailureKind.TRANSIENT) == timedelta(0)
    assert not await pool.report_auth_rejected(lease)
    with pytest.raises(ServingAccountsBusy):
        await pool.acquire(GROK_PROVIDER, selection=EXCLUSIVE)

    pool.release(rotated)
    assert (await acquire_grok(pool)).identity == rotated.identity
