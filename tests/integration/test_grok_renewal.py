from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient

from app.core.clients import grok, xai_oauth
from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.core.upstream_proxy import UpstreamProxyRouteError
from app.core.utils.time import utcnow
from app.db.models import ProviderAccount, ProviderAccountModelSync
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository
from tests.integration.model_source_helpers import _enable_api_key_auth
from tests.integration.test_grok_client_catalog import _SYNC, _grok_ids, _key, _onboard
from tests.integration.test_grok_device_onboarding_api import _jwt
from tests.integration.test_grok_source_preview import _ALPHA, _BETA
from tests.snapshot_helpers import prepare_read_snapshot

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_NAME = "subject-a"
_ACCOUNTS = "/api/provider-accounts"


async def _expire(name: str = _NAME) -> None:
    async with SessionLocal() as session, session.begin():
        account = await session.get(ProviderAccount, ("grok", name))
        assert account is not None
        account.access_expires_at = datetime(2000, 1, 1)


async def _pass() -> None:
    from app.modules.model_sources.grok_renewal import GrokRenewalScheduler

    await GrokRenewalScheduler().run_once()


async def test_guardian_loop_has_one_owner_and_stops_before_another_batch(
    async_client: AsyncClient, expired: AsyncMock, monkeypatch: pytest.MonkeyPatch
):
    from app.modules.model_sources import grok_renewal

    await _onboard(async_client, "subject-b")
    await _expire("subject-b")
    with monkeypatch.context() as scoped:
        scoped.setattr(grok_renewal.shutdown, "is_draining", lambda: True)
        await _pass()
        expired.assert_not_awaited()
    monkeypatch.setattr(grok_renewal, "_BATCH_SIZE", 1)
    observed = asyncio.Event()

    async def once(**kwargs):
        observed.set()
        return _fresh()

    expired.side_effect = once
    scheduler = grok_renewal.build_grok_renewal_scheduler()
    await scheduler.start()
    task = scheduler._task
    try:
        await scheduler.start()
        assert scheduler._task is task
        await asyncio.wait_for(observed.wait(), 5)
    finally:
        await scheduler.stop()
    assert task is not None and task.done() and scheduler._task is None
    await scheduler.run_once()
    expired.assert_awaited_once()
    assert expired.await_args is not None and expired.await_args.kwargs["allow_direct_egress"] is True
    rows = (await async_client.get(_ACCOUNTS)).json()["accounts"]
    assert {row["accountKey"]: row["sourceSetup"]["status"] for row in rows} == {
        _NAME: "configured",
        "subject-b": "reauth_required",
    }


async def test_paused_and_live_accounts_are_skipped_while_one_failure_is_isolated(
    async_client: AsyncClient, expired: AsyncMock
):
    for key in ("paused", "still-live", "subject-b"):
        await _onboard(async_client, key)
        if key != "still-live":
            await _expire(key)
        else:
            async with SessionLocal() as session, session.begin():
                row = await session.get(ProviderAccount, ("grok", key))
                assert row is not None
                row.access_expires_at = utcnow() + timedelta(minutes=5)
    path = f"{_ACCOUNTS}/grok/paused/state"
    assert (await async_client.post(path, json={"state": "paused"})).status_code == 200
    expired.side_effect = [xai_oauth.XaiOAuthError("invalid_grant", "rejected", 400), _fresh("subject-b")]
    await _pass()
    await _pass()
    assert expired.await_count == 2
    rows = (await async_client.get(_ACCOUNTS)).json()["accounts"]
    assert {row["accountKey"]: row["sourceSetup"]["status"] for row in rows} == {
        _NAME: "reauth_required",
        "paused": "account_inactive",
        "still-live": "configured",
        "subject-b": "configured",
    }


def _fresh(subject: str = _NAME) -> xai_oauth.XaiTokens:
    return xai_oauth.XaiTokens(_jwt({"sub": subject}), "rotated-fixture", utcnow() + timedelta(hours=1), None)


@pytest.fixture
async def expired(async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    monkeypatch.setattr(grok, "list_grok_models", AsyncMock(return_value=[_ALPHA]))
    await _onboard(async_client, _NAME)
    await _expire()
    refresh = AsyncMock(return_value=_fresh())
    monkeypatch.setattr(xai_oauth, "refresh_xai_tokens", refresh)
    return refresh


async def _status(client: AsyncClient) -> tuple[str, str, list[str]]:
    (row,) = (await client.get(_ACCOUNTS)).json()["accounts"]
    return row["state"], row["sourceSetup"]["status"], row["sourceSetup"]["models"]


async def test_guardian_is_the_only_trigger_and_preserves_operator_policy(
    async_client: AsyncClient, expired: AsyncMock, monkeypatch: pytest.MonkeyPatch
):
    from app.modules.model_sources import grok_renewal

    c = async_client
    await _enable_api_key_auth(c)
    (source,) = (await c.get("/api/model-sources/")).json()["sources"]
    source_path = f"/api/model-sources/{source['id']}"
    _, key = await _key(c, "ready", assignedSourceIds=[source["id"]])
    before = (await c.get(_ACCOUNTS)).json()["accounts"][0]
    assert (await c.post(_SYNC, json={"accountKey": _NAME})).json()["status"] == "reauth_required"
    assert (await c.post(f"{_SYNC}/preview", json={"accountKey": _NAME})).json()["status"] == "reauth_required"
    assert not _grok_ids((await c.get("/v1/models", headers=key)).json()["data"])
    assert (await c.put("/api/settings", json={"authGuardianEnabled": False})).status_code == 200
    await _pass()
    assert (await c.put("/api/settings", json={"authGuardianEnabled": True})).status_code == 200
    with monkeypatch.context() as scoped:
        scoped.setattr(get_settings(), "leader_election_enabled", False)
        await _pass()
    with monkeypatch.context() as scoped:
        scoped.setattr(grok_renewal, "_get_leader_election", lambda: AsyncMock())
        await _pass()
    assert (await c.patch(source_path, json={"isEnabled": False})).status_code == 200
    await _pass()
    assert (await c.patch(source_path, json={"isEnabled": True})).status_code == 200
    with monkeypatch.context() as scoped:
        scoped.setattr(
            grok_renewal, "resolve_upstream_route", AsyncMock(side_effect=UpstreamProxyRouteError("unavailable"))
        )
        await _pass()
    expired.assert_not_awaited()
    monkeypatch.setattr(grok, "list_grok_models", AsyncMock(return_value=[_ALPHA, _BETA]))
    await _pass()
    await _pass()
    assert expired.await_count == 1
    assert await _status(c) == ("active", "configured", ["grok/alpha"])
    assert (await c.get(_ACCOUNTS)).json()["accounts"][0]["providerAccountRef"] == before["providerAccountRef"]
    assert (await c.get("/api/model-sources/")).json()["sources"][0]["models"] == source["models"]
    async with SessionLocal() as session:
        repo = ProviderAccountRepository(session, TokenEncryptor())
        row = await repo.get(ProviderKey.GROK, _NAME)
        assert row is not None and row.access_expires_at is not None and row.access_expires_at > utcnow()
        assert repo.decrypt_credentials(row).refresh_token == "rotated-fixture"


@pytest.mark.parametrize(
    "outcome", ["rejected", "timeout", "subject", "conflict", "no-expiry", "stale-expiry", "redirect"]
)
async def test_refused_or_uncertain_exchange_cannot_be_replayed(
    async_client: AsyncClient, expired: AsyncMock, outcome: str, caplog: pytest.LogCaptureFixture
):
    if outcome == "subject":
        expired.return_value = _fresh("other")
    elif outcome == "conflict":
        expired.return_value = xai_oauth.XaiTokens(
            _jwt({"sub": "other"}), "private-rotation", utcnow() + timedelta(hours=1), None, _jwt({"sub": _NAME})
        )
    elif outcome in ("no-expiry", "stale-expiry"):
        expiry = None if outcome == "no-expiry" else datetime(2000, 1, 1)
        expired.return_value = xai_oauth.XaiTokens(_jwt({"sub": _NAME}), "private-rotation", expiry, None)
    elif outcome == "timeout":
        expired.side_effect = TimeoutError("private-detail")
    else:
        code, status = ("invalid_grant", 400) if outcome == "rejected" else ("http_307", 307)
        expired.side_effect = xai_oauth.XaiOAuthError(code, "private-detail", status)
    await _pass()
    await _pass()
    assert expired.await_count == 1
    state = "reauth_required" if outcome == "rejected" else "active"
    assert await _status(async_client) == (state, "reauth_required", [])
    await _check_recovery(async_client, "rejected" if outcome == "rejected" else "unconfirmed", "reauth_required")
    async with SessionLocal() as session:
        repo = ProviderAccountRepository(session, TokenEncryptor())
        row = await repo.get(ProviderKey.GROK, _NAME)
        assert row is not None and repo.decrypt_credentials(row).access_token == "fixture-" + _NAME
    assert "private-" not in caplog.text


async def _check_recovery(client: AsyncClient, reason: str | None, setup_status: str) -> None:
    listing = await client.get(_ACCOUNTS, params={"provider": "grok"})
    assert listing.status_code == 200 and "private-detail" not in listing.text
    (row,) = listing.json()["accounts"]
    setup = row["sourceSetup"]
    assert setup["status"] == setup_status and setup.get("accessRecovery") == reason
    assert setup["models"] == []
    if reason == "retry":
        async with SessionLocal() as session:
            sync = await session.get(ProviderAccountModelSync, ("grok", _NAME))
            assert sync is not None
            assert setup["retryNotBefore"] == (sync.attempted_at + timedelta(minutes=5)).isoformat() + "Z"
    else:
        assert "retryNotBefore" not in setup
    path = "/api/dashboard/overview"
    await prepare_read_snapshot(path)
    for period in ("1d", "7d", "30d"):
        response = await client.get(path, params={"timeframe": period})
        assert response.status_code == 200 and _NAME not in response.text and "private-detail" not in response.text
        pool = response.json()["summary"]["pool"]
        assert pool["grokReauthRequiredAccounts"] == int(setup_status == "reauth_required")
        assert pool.get("grokRenewingAccounts", 0) == int(reason == "renewing")
        assert pool.get("grokRetryAccounts", 0) == int(reason == "retry")
        assert pool["grokUnsupportedModels"] == ["grok/alpha"]
        assert pool["reauthRequiredAccounts"] == 0


async def test_recovery_progress_matches_overview_until_rejected(async_client: AsyncClient, expired: AsyncMock):
    started, release = asyncio.Event(), asyncio.Event()

    async def hold(**kwargs):
        started.set()
        await release.wait()
        raise xai_oauth.XaiOAuthError("http_429", "private-detail", 429)

    expired.side_effect = hold
    task = asyncio.create_task(_pass())
    try:
        await asyncio.wait_for(started.wait(), 5)
        await _check_recovery(async_client, "renewing", "syncing")
    finally:
        release.set()
        await task
    await _check_recovery(async_client, "retry", "syncing")
    async with SessionLocal() as session, session.begin():
        sync = await session.get(ProviderAccountModelSync, ("grok", _NAME))
        account = await session.get(ProviderAccount, ("grok", _NAME))
        assert sync is not None and account is not None
        account.last_refresh -= timedelta(hours=6)
        sync.grant_refreshed_at = account.last_refresh
        sync.attempted_at -= timedelta(minutes=6)
    await _check_recovery(async_client, "retry", "syncing")
    expired.assert_awaited_once()
    expired.side_effect = xai_oauth.XaiOAuthError("invalid_grant", "private-detail", 400)
    await _pass()
    await _check_recovery(async_client, "rejected", "reauth_required")
    assert expired.await_count == 2


async def test_recovery_ignores_stale_claim_and_superseded_grant(
    async_client: AsyncClient, expired: AsyncMock, monkeypatch: pytest.MonkeyPatch
):
    now = utcnow() + timedelta(minutes=2)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: now)
    monkeypatch.setattr("app.modules.model_sources.grok_onboarding.utcnow", lambda: now)
    async with SessionLocal() as session, session.begin():
        sync = await session.get(ProviderAccountModelSync, ("grok", _NAME))
        assert sync is not None
        sync.status, sync.attempted_at = "renewal_claimed", now - timedelta(minutes=1)
    await _check_recovery(async_client, "unconfirmed", "reauth_required")
    async with SessionLocal() as session, session.begin():
        sync = await session.get(ProviderAccountModelSync, ("grok", _NAME))
        assert sync is not None
        sync.status, sync.attempted_at = "renewal_retry", now
        sync.grant_refreshed_at = now - timedelta(days=1)
    await _check_recovery(async_client, None, "reauth_required")
    await async_client.post(f"{_ACCOUNTS}/grok/{_NAME}/state", json={"state": "paused"})
    await _check_recovery(async_client, None, "account_inactive")
    expired.assert_not_awaited()


@pytest.mark.parametrize("status", [429, 503])
async def test_http_refusal_has_one_delayed_retry(async_client: AsyncClient, expired: AsyncMock, status: int):
    expired.side_effect = xai_oauth.XaiOAuthError(f"http_{status}", "private-detail", status)
    for attempts in (1, 2, 2):
        await _pass()
        await _pass()
        assert expired.await_count == attempts
        if attempts == 1:
            await _check_recovery(async_client, "retry", "syncing")
        else:
            await _check_recovery(async_client, "exhausted", "reauth_required")
        async with SessionLocal() as session, session.begin():
            sync = await session.get(ProviderAccountModelSync, ("grok", _NAME))
            account = await session.get(ProviderAccount, ("grok", _NAME))
            assert sync is not None and account is not None
            account.last_refresh -= timedelta(hours=6)
            sync.grant_refreshed_at = account.last_refresh
            sync.attempted_at -= timedelta(minutes=10)


@pytest.mark.parametrize("change", ["pause", "replace", "rejection", "delete", "cancel", "overlap"])
async def test_concurrent_renewal_fences_late_responses(async_client: AsyncClient, expired: AsyncMock, change: str):
    started, release = asyncio.Event(), asyncio.Event()

    async def held(**kwargs):
        started.set()
        await release.wait()
        if change == "rejection":
            raise xai_oauth.XaiOAuthError("invalid_grant", "private-detail", 400)
        return _fresh()

    expired.side_effect = held
    task = asyncio.create_task(_pass())
    try:
        await asyncio.wait_for(started.wait(), 5)
        await _pass()
        assert expired.await_count == 1
        path = f"{_ACCOUNTS}/grok/{_NAME}"
        if change == "pause":
            assert (await async_client.post(path + "/state", json={"state": "paused"})).status_code == 200
        if change in ("replace", "rejection"):
            await _onboard(async_client, _NAME)
        if change == "delete":
            assert (await async_client.delete(path)).status_code == 200
        if change == "cancel":
            task.cancel()
    finally:
        release.set()
        if change == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await task
    await _pass()
    assert expired.await_count == 1
    if change == "delete":
        assert not (await async_client.get(_ACCOUNTS)).json()["accounts"]
    elif change == "pause":
        assert await _status(async_client) == ("paused", "account_inactive", [])
    elif change == "cancel":
        assert await _status(async_client) == ("active", "reauth_required", [])
    else:
        assert await _status(async_client) == ("active", "configured", ["grok/alpha"])
        async with SessionLocal() as session:
            repo = ProviderAccountRepository(session, TokenEncryptor())
            row = await repo.get(ProviderKey.GROK, _NAME)
            expected = "rotated-fixture" if change == "overlap" else "fixture-refresh"
            assert row is not None and repo.decrypt_credentials(row).refresh_token == expected


async def test_rotated_grant_needs_its_own_catalog(
    async_client: AsyncClient, expired: AsyncMock, monkeypatch: pytest.MonkeyPatch
):
    inventory = AsyncMock(side_effect=grok.GrokUpstreamError("failed", "private-detail", 503))
    monkeypatch.setattr(grok, "list_grok_models", inventory)
    await _pass()
    assert await _status(async_client) == ("active", "catalog_unavailable", [])
    await _check_recovery(async_client, None, "catalog_unavailable")
    assert not _grok_ids((await async_client.get("/api/models")).json()["models"])
    await _pass()
    assert inventory.await_count == 1
    inventory.side_effect = None
    inventory.return_value = [_ALPHA]
    assert (await async_client.post(_SYNC, json={"accountKey": _NAME})).json()["status"] == "configured"
    assert await _status(async_client) == ("active", "configured", ["grok/alpha"])
    assert expired.await_count == 1
