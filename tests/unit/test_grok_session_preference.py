from __future__ import annotations

from collections.abc import Callable

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import TokenEncryptor
from app.modules.account_providers import serving
from app.modules.account_providers.descriptors import GROK_PROVIDER
from app.modules.account_providers.serving import (
    ProviderServingPool,
    ServingFailureKind,
    ServingLease,
    ServingPreference,
    ServingSelection,
)
from app.modules.account_providers.states import ProviderAccountState
from tests.unit.test_account_provider_serving import _FakeClock as FakeClock
from tests.unit.test_account_provider_serving import _pool as make_pool
from tests.unit.test_account_provider_serving import _seed as seed_account
from tests.unit.test_account_provider_serving import clock as clock
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory

pytestmark = pytest.mark.unit


@pytest.fixture
async def pool(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor, clock: FakeClock
) -> ProviderServingPool:
    for key in ("a", "b", "c"):
        await seed_account(session_factory, encryptor, GROK_PROVIDER, key)
    return make_pool(session_factory, encryptor, clock)


async def _pick(pool: ProviderServingPool, key: bytes = b"local-digest", *, age: int = 100) -> ServingLease:
    selection = ServingSelection(exclusive=True, preference=ServingPreference(key=key, max_age_seconds=age))
    lease = await pool.acquire(GROK_PROVIDER, selection=selection)
    assert lease is not None
    assert "local-digest" not in repr(lease) and "local-digest" not in repr(selection)
    return lease


async def _complete(pool: ProviderServingPool, key: bytes = b"local-digest", *, age: int = 100) -> str:
    lease = await _pick(pool, key, age=age)
    pool.report_success(lease)
    return lease.account_key


async def test_success_renews_a_preference_and_expiry_restores_fair_selection(
    pool: ProviderServingPool, clock: FakeClock
) -> None:
    assert await _complete(pool) == "a"
    clock.advance(99)
    assert await _complete(pool) == "a"
    clock.advance(99)
    assert await _complete(pool) == "a"
    clock.advance(100)
    assert await _complete(pool) == "b"
    clock.advance(10)
    assert await _complete(pool, age=5) == "c"
    assert await _complete(pool, age=0) == "a"
    assert await _complete(pool, age=0) == "b"


async def test_failed_or_released_attempt_does_not_establish_preference(
    pool: ProviderServingPool, clock: FakeClock
) -> None:
    cancelled = await _pick(pool)
    pool.release(cancelled)
    pool.report_success(cancelled)
    assert cancelled.account_key == "a"
    failed = await _pick(pool)
    assert failed.account_key == "b"
    cooldown = pool.report_failure(failed, ServingFailureKind.TRANSIENT)
    clock.advance(cooldown.total_seconds())
    assert await _complete(pool) == "c"
    assert await _complete(pool) == "c"


@pytest.mark.parametrize("kind", list(ServingFailureKind))
async def test_preference_cannot_override_cooldown(pool: ProviderServingPool, kind: ServingFailureKind) -> None:
    assert await _complete(pool) == "a"
    failed = await _pick(pool)
    assert failed.account_key == "a"
    pool.report_failure(failed, kind)
    assert await _complete(pool) == "b"
    assert await _complete(pool) == "b"


async def test_first_success_wins_over_late_initial_request(pool: ProviderServingPool) -> None:
    early, late = await _pick(pool), await _pick(pool)
    assert early.account_key != late.account_key
    pool.report_success(late)
    pool.report_success(early)
    assert await _complete(pool) == late.account_key


async def test_occupied_preference_survives_spillover_finishing_last(pool: ProviderServingPool) -> None:
    assert await _complete(pool) == "a"
    held, alternate = await _pick(pool), await _pick(pool)
    assert (held.account_key, alternate.account_key) == ("a", "b")
    pool.release(held)
    pool.report_success(alternate)
    assert await _complete(pool) == "a"


async def test_success_can_rebind_an_inactive_preference(
    pool: ProviderServingPool, session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    assert await _complete(pool) == "a"
    await seed_account(session_factory, encryptor, GROK_PROVIDER, "a", ProviderAccountState.PAUSED)
    assert await _complete(pool) == "b"
    await seed_account(session_factory, encryptor, GROK_PROVIDER, "a")
    assert await _complete(pool) == "b"


async def test_preference_capacity_evicts_least_recently_successful(
    pool: ProviderServingPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(serving, "_MAX_SERVING_PREFERENCES", 2)
    assert await _complete(pool, b"one") == "a"
    assert await _complete(pool, b"two") == "b"
    assert await _complete(pool, b"one") == "a"
    assert await _complete(pool, b"three") == "c"
    assert await _complete(pool, b"one") == "a"
    assert await _complete(pool, b"three") == "c"
    assert await _complete(pool, b"new") == "b"
    assert await _complete(pool, b"two") == "a"
