from __future__ import annotations

from datetime import timedelta

import pytest

from app.modules.account_providers import serving
from app.modules.account_providers.catalog_repository import replace_capabilities
from app.modules.account_providers.descriptors import CURSOR_PROVIDER, GEMINI_PROVIDER, GROK_PROVIDER
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ServingFailureKind, ServingOwner, ServingSelection
from app.modules.account_providers.states import ProviderAccountState
from tests.unit.test_account_provider_serving import _pool, _seed
from tests.unit.test_account_provider_serving import clock as clock
from tests.unit.test_account_provider_serving import encryptor as encryptor
from tests.unit.test_account_provider_serving import session_factory as session_factory
from tests.unit.test_provider_project_grants import _observe

pytestmark = pytest.mark.unit
MODEL = "gemini-native"
PROJECT = "project-a"


@pytest.fixture
async def pool(session_factory, encryptor, clock):
    for key in ("a", "b"):
        await _seed(session_factory, encryptor, GEMINI_PROVIDER, key, provider_project_id=PROJECT)
        async with session_factory() as session:
            await _observe(session, ProviderAccountRepository(session, encryptor), GEMINI_PROVIDER.key, key, MODEL)
    return _pool(session_factory, encryptor, clock)


@pytest.mark.parametrize(
    "kind, seconds", [(ServingFailureKind.RATE_LIMITED, 60), (ServingFailureKind.QUOTA_EXHAUSTED, 120)]
)
async def test_project_pause_blocks_second_grant(pool, clock, kind, seconds):
    selection = ServingSelection(upstream_model=MODEL, provider_project_id=PROJECT, exclusive=True)
    lease = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    assert lease is not None and lease.account_key == "a"
    assert pool.report_failure(lease, kind) == timedelta(seconds=seconds)
    assert await pool.acquire(GEMINI_PROVIDER, selection=selection) is None
    clock.advance(seconds)
    recovered = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    assert recovered is not None and recovered.account_key == "b"
    pool.release(recovered)


async def test_scope_isolation(pool, session_factory, encryptor, clock):
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "c", provider_project_id="project-b")
    async with session_factory() as session:
        repo = ProviderAccountRepository(session, encryptor)
        await replace_capabilities(session, GEMINI_PROVIDER.key, "a", [MODEL, "other-model"])
        await _observe(session, repo, GEMINI_PROVIDER.key, "c", MODEL)
    selection = ServingSelection(upstream_model=MODEL, exclusive=True)
    lease = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    assert lease is not None and lease.account_key == "a"
    pool.report_failure(lease, ServingFailureKind.RATE_LIMITED)
    assert pool.cooldown_remaining(GEMINI_PROVIDER, "a") == timedelta(0)
    assert pool.project_cooldown_remaining(PROJECT, MODEL) == timedelta(seconds=60)
    other = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    assert other is not None and other.account_key == "c"
    pool.release(other)
    different = await pool.acquire(GEMINI_PROVIDER, selection=ServingSelection(upstream_model="other-model"))
    assert different is not None and different.account_key == "a"
    pool.report_success(different)
    unscoped = await pool.acquire(GEMINI_PROVIDER, selection=ServingSelection(allowed_account_keys=frozenset({"a"})))
    assert unscoped is not None
    pool.report_success(unscoped)
    assert pool.project_cooldown_remaining(PROJECT, MODEL) == timedelta(seconds=60)
    fresh = await _pool(session_factory, encryptor, clock).acquire(GEMINI_PROVIDER, selection=selection)
    assert fresh is not None and fresh.account_key == "a"


async def test_inflight_success_and_stale_report_preserve_pause(pool, clock):
    selection = ServingSelection(upstream_model=MODEL, exclusive=True)
    first = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    second = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    assert first is not None and second is not None
    pool.report_failure(first, ServingFailureKind.RATE_LIMITED)
    assert await pool.lease_is_current(second)
    assert await pool.acquire(GEMINI_PROVIDER, selection=selection) is None
    clock.advance(10)
    pool.report_success(second)
    assert pool.report_failure(second, ServingFailureKind.QUOTA_EXHAUSTED) == timedelta(0)
    assert pool.project_cooldown_remaining(PROJECT, MODEL) == timedelta(seconds=50)
    clock.advance(50)
    next_lease = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    assert next_lease is not None and next_lease.account_key == first.account_key
    pool.report_success(first)
    assert await pool.lease_is_current(next_lease)
    assert pool.report_failure(next_lease, ServingFailureKind.QUOTA_EXHAUSTED) == timedelta(seconds=240)
    clock.advance(240)
    recovered = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    assert recovered is not None
    pool.report_success(recovered)
    again = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    assert again is not None
    assert pool.report_failure(again, ServingFailureKind.RATE_LIMITED) == timedelta(seconds=60)


async def test_concurrent_pressure_keeps_longer_deadline(pool, clock):
    selection = ServingSelection(upstream_model=MODEL, exclusive=True)
    first = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    second = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    assert first is not None and second is not None
    assert pool.report_failure(first, ServingFailureKind.RATE_LIMITED, retry_after_seconds=500) == timedelta(
        seconds=500
    )
    clock.advance(5)
    assert pool.report_failure(second, ServingFailureKind.RATE_LIMITED) == timedelta(seconds=120)
    assert pool.project_cooldown_remaining(PROJECT, MODEL) == timedelta(seconds=495)


@pytest.mark.parametrize("hint, expected", [(None, 60), (-1, 60), (0, 60), (1, 60), (85, 85), (10**400, 600)])
async def test_retry_after_floor_and_cap(pool, hint, expected):
    lease = await pool.acquire(GEMINI_PROVIDER, selection=ServingSelection(upstream_model=MODEL))
    assert lease is not None
    delay = pool.report_failure(lease, ServingFailureKind.RATE_LIMITED, retry_after_seconds=hint)
    assert delay == pool.project_cooldown_remaining(PROJECT, MODEL) == timedelta(seconds=expected)


async def test_transient_is_account_only_and_owner_cannot_spill(pool, clock):
    selection = ServingSelection(upstream_model=MODEL, exclusive=True)
    first = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    assert first is not None
    owner = ServingSelection(upstream_model=MODEL, required_owner=ServingOwner.from_lease(first), exclusive=True)
    assert pool.report_failure(first, ServingFailureKind.TRANSIENT) == timedelta(seconds=30)
    assert pool.project_cooldown_remaining(PROJECT, MODEL) == timedelta(0)
    assert await pool.acquire(GEMINI_PROVIDER, selection=owner) is None
    second = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    assert second is not None and second.account_key == "b"
    pool.report_success(second)
    clock.advance(30)
    again = await pool.acquire(GEMINI_PROVIDER, selection=owner)
    assert again is not None and again.account_key == first.account_key
    assert pool.report_failure(again, ServingFailureKind.TRANSIENT) == timedelta(seconds=60)


async def test_expiry_respects_pause_and_missing_confirmation(pool, session_factory, encryptor, clock):
    selection = ServingSelection(upstream_model=MODEL, exclusive=True)
    lease = await pool.acquire(GEMINI_PROVIDER, selection=selection)
    assert lease is not None
    pool.report_failure(lease, ServingFailureKind.RATE_LIMITED)
    await _seed(
        session_factory, encryptor, GEMINI_PROVIDER, "a", ProviderAccountState.PAUSED, provider_project_id=PROJECT
    )
    await _seed(session_factory, encryptor, GEMINI_PROVIDER, "b", provider_project_id=PROJECT, access="replacement")
    clock.advance(60)
    assert await pool.acquire(GEMINI_PROVIDER, selection=selection) is None


@pytest.mark.parametrize("provider", [GROK_PROVIDER, CURSOR_PROVIDER, GEMINI_PROVIDER])
async def test_non_model_or_other_provider_keeps_account_health(pool, session_factory, encryptor, provider):
    if provider != GEMINI_PROVIDER:
        await _seed(session_factory, encryptor, provider, "a", provider_project_id=PROJECT)
        async with session_factory() as session:
            await _observe(session, ProviderAccountRepository(session, encryptor), provider.key, "a", MODEL)
    selection = ServingSelection(upstream_model=MODEL if provider != GEMINI_PROVIDER else None)
    lease = await pool.acquire(provider, selection=selection)
    assert lease is not None
    assert pool.report_failure(lease, ServingFailureKind.RATE_LIMITED) == timedelta(seconds=60)
    assert pool.cooldown_remaining(provider, "a") == timedelta(seconds=60)
    assert pool.project_cooldown_remaining(PROJECT, MODEL) == timedelta(0)


@pytest.mark.parametrize("model", [None, MODEL])
async def test_long_failure_streak_saturates(pool, clock, model):
    lease = await pool.acquire(GEMINI_PROVIDER, selection=ServingSelection(upstream_model=model))
    assert lease is not None
    for _ in range(1100):
        delay = pool.report_failure(lease, ServingFailureKind.RATE_LIMITED)
        assert delay <= timedelta(minutes=10)
        clock.advance(delay.total_seconds())
    assert delay == timedelta(minutes=10)


async def test_history_prunes_expired_scopes_only(pool, clock, monkeypatch):
    from dataclasses import replace

    monkeypatch.setattr(serving, "_MAX_PROJECT_HISTORY", 2)
    lease = await pool.acquire(GEMINI_PROVIDER, selection=ServingSelection(upstream_model=MODEL))
    assert lease is not None
    pool.report_failure(lease, ServingFailureKind.RATE_LIMITED, retry_after_seconds=500)
    for i in range(4):
        pool.report_failure(replace(lease, _confirmed_model=str(i)), ServingFailureKind.RATE_LIMITED)
        clock.advance(60)
    assert pool.project_cooldown_remaining(PROJECT, MODEL) == timedelta(seconds=260)
    assert len(pool._project_cooldowns) == 2
