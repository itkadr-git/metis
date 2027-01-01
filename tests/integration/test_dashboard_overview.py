from __future__ import annotations

import os
import time
from datetime import datetime, timedelta

import pytest

from app.core.crypto import TokenEncryptor
from app.core.utils.time import naive_utc_to_epoch, utcnow
from app.db.models import Account, AccountStatus, ApiKey, ProviderAccount, ProviderAccountModelSync, RequestLog
from app.db.session import SessionLocal
from app.modules.accounts.repository import AccountsRepository
from app.modules.accounts.schemas import AccountSummary
from app.modules.dashboard.weekly_pace import _weekly_timing
from app.modules.request_logs.repository import RequestLogsRepository
from app.modules.usage.repository import UsageRepository
from tests.snapshot_helpers import prepare_read_snapshot

pytestmark = pytest.mark.integration


def _make_account(
    account_id: str,
    email: str,
    plan_type: str = "plus",
    status: AccountStatus = AccountStatus.ACTIVE,
) -> Account:
    encryptor = TokenEncryptor()
    return Account(
        id=account_id,
        email=email,
        plan_type=plan_type,
        access_token_encrypted=encryptor.encrypt("access"),
        refresh_token_encrypted=encryptor.encrypt("refresh"),
        id_token_encrypted=encryptor.encrypt("id"),
        last_refresh=utcnow(),
        status=status,
        deactivation_reason=None,
    )


def test_weekly_credit_pace_timing_treats_naive_reset_as_utc():
    if not hasattr(time, "tzset"):
        pytest.skip("tzset is required to simulate non-UTC local time")

    original_tz = os.environ.get("TZ")
    os.environ["TZ"] = "Asia/Seoul"
    time.tzset()
    try:
        fixed_now = datetime(2026, 5, 18, 12, 0, 0)
        reset_at = fixed_now + timedelta(days=4)
        now_ms = naive_utc_to_epoch(fixed_now) * 1000.0
        timing = _weekly_timing(
            AccountSummary(
                account_id="acc_tz",
                email="tz@example.com",
                display_name="tz@example.com",
                plan_type="pro",
                status="active",
                reset_at_secondary=reset_at,
                window_minutes_secondary=10080,
                capacity_credits_secondary=50_400.0,
                remaining_credits_secondary=40_320.0,
            ),
            now_ms,
        )
    finally:
        if original_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original_tz
        time.tzset()

    assert timing is not None
    assert timing[2] == pytest.approx(naive_utc_to_epoch(reset_at) * 1000.0)


@pytest.mark.asyncio
async def test_dashboard_overview_pool_summary(async_client, db_setup, monkeypatch):
    from app.core.balancer import PERMANENT_FAILURE_CODES
    from app.core.config.settings import get_settings

    monkeypatch.setattr(get_settings(), "autologin_backend", "connector")
    monkeypatch.setattr("app.modules.dashboard.service.auto_relogin_coverage", lambda _: pytest.fail("unexpected read"))
    today = utcnow().date()
    plus = _make_account("plus", "plus@example.com")
    plus.subscription_expires_on = today
    paused = _make_account("paused", "paused@example.com", "pro", AccountStatus.PAUSED)
    warning = _make_account("warning", "warning@example.com", status=AccountStatus.REAUTH_REQUIRED)
    warning.deactivation_reason = PERMANENT_FAILURE_CODES["refresh_token_expired"]
    revoked = _make_account("revoked", "revoked@example.com", "pro", AccountStatus.REAUTH_REQUIRED)
    revoked.deactivation_reason = PERMANENT_FAILURE_CODES["token_revoked"]
    revoked.subscription_expires_on = today - timedelta(days=1)
    free = _make_account("free", "free@example.com", "free")
    expired = _make_account("expired", "expired@example.com", "free")
    expired.subscription_expires_on = today - timedelta(days=1)
    deleted = _make_account("deleted", "deleted@example.com", "pro")
    deleted.delete_requested_at = utcnow()
    blocked = _make_account("blocked", "blocked@example.com", "pro", AccountStatus.QUOTA_EXCEEDED)
    deactivated = _make_account("deactivated", "deactivated@example.com", "pro", AccountStatus.DEACTIVATED)

    async with SessionLocal() as session:
        session.add_all([plus, paused, warning, revoked, free, expired, deleted, blocked, deactivated])
        await session.commit()

    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview?timeframe=1d")
    assert response.status_code == 200
    assert response.json()["summary"]["pool"] == {
        "totalAccounts": 8,
        "activeAccounts": 3,
        "routableAccounts": 4,
        "reauthRequiredAccounts": 2,
        "reauthRoutableAccounts": 1,
        "rateLimitedAccounts": 0,
        "autologinCoverage": "connector",
        "grokReauthRequiredAccounts": 0,
        "expiredSubscriptionAccounts": 2,
        "capacityCreditsPrimary": 450,
        "capacityCreditsSecondary": 15120,
        "capacityCreditsMonthly": 2268,
    }


@pytest.mark.asyncio
async def test_codex_availability_matches_live_list_without_counting_past_signin_errors(
    async_client, tmp_path, monkeypatch
):
    from app.core.balancer import PERMANENT_FAILURE_CODES
    from app.core.config.settings import get_settings
    from app.modules.autologin.local.store import LocalAutologinStore
    from tests.unit.test_proxy_account_eligibility import _jwt

    store = LocalAutologinStore(tmp_path / "availability", TokenEncryptor())
    monkeypatch.setattr(get_settings(), "autologin_backend", "internal")
    monkeypatch.setattr(LocalAutologinStore, "from_settings", classmethod(lambda cls: store))
    n = store.create_account("history")
    store.set_account_email(n, "active@example.org")
    store.mark_onboarding(n, "done", account_id="active")
    store.save_state(n, state="failed", step="account_blocked", halt=True)
    warning = AccountStatus.REAUTH_REQUIRED
    statuses = {
        "active": AccountStatus.ACTIVE,
        "unknown-expiry": warning,
        "revoked": warning,
        "expired": warning,
        "current": warning,
        "paused": AccountStatus.PAUSED,
        "limited": AccountStatus.RATE_LIMITED,
        "exhausted": AccountStatus.QUOTA_EXCEEDED,
        "off": AccountStatus.DEACTIVATED,
    }
    accounts = {name: _make_account(name, f"{name}@example.org", status=status) for name, status in statuses.items()}
    accounts["revoked"].deactivation_reason = PERMANENT_FAILURE_CODES["token_revoked"]
    accounts["current"].deactivation_reason = PERMANENT_FAILURE_CODES["refresh_token_expired"]
    for name, delta in (("revoked", 3600), ("current", 3600), ("expired", -3600)):
        accounts[name].access_token_encrypted = TokenEncryptor().encrypt(_jwt(expires_at=int(time.time()) + delta))
    async with SessionLocal() as db:
        db.add_all(accounts.values())
        await db.commit()
    await prepare_read_snapshot("/api/dashboard/overview")
    overview = await async_client.get("/api/dashboard/overview")
    listing = await async_client.get("/api/accounts")
    assert overview.status_code == listing.status_code == 200
    pool = overview.json()["summary"]["pool"]
    assert pool["autologinAttentionActiveRecords"] == 1 and pool["autologinStoppedAccounts"] == 0
    assert pool["totalAccounts"] == 9 and pool["activeAccounts"] == 1
    assert pool["reauthRequiredAccounts"] == 4 and pool["reauthRoutableAccounts"] == 2
    assert all("poolRoutable" not in row for row in overview.json()["accounts"])
    decisions = {row["accountId"]: row["poolRoutable"] for row in listing.json()["accounts"]}
    assert decisions.keys() == statuses.keys()
    assert {name for name, eligible in decisions.items() if eligible} == {"active", "current", "unknown-expiry"}
    assert sum(decisions.values()) == pool["routableAccounts"] == 3
    assert not store.queue_items() and not store.current_attempt()


@pytest.mark.asyncio
@pytest.mark.parametrize("broken_file", ["registry.json", "queue.json"])
async def test_dashboard_signin_read_error_and_recovery(async_client, db_setup, tmp_path, monkeypatch, broken_file):
    from app.core.config.settings import get_settings
    from app.modules.autologin.local.store import LocalAutologinStore
    from app.modules.read_snapshots.service import SnapshotReader

    store = LocalAutologinStore(tmp_path / "signin", TokenEncryptor())
    monkeypatch.setattr(get_settings(), "autologin_backend", "internal")
    monkeypatch.setattr(LocalAutologinStore, "from_settings", classmethod(lambda cls: store))
    async with SessionLocal() as session, session.begin():
        for name in ("one", "two"):
            session.add(_make_account(name, f"{name}@example.org", status=AccountStatus.REAUTH_REQUIRED))
        session.add(_make_account("working", "working@example.org"))

    path = "/api/dashboard/overview"
    broken = store.root / broken_file
    broken.write_text("private-test-marker", encoding="utf-8")
    await prepare_read_snapshot(path)
    for timeframe in ("1d", "7d", "30d"):
        response = await async_client.get(path, params={"timeframe": timeframe})
        assert response.status_code == 200
        pool = response.json()["summary"]["pool"]
        assert pool["reauthRequiredAccounts"] == 2
        assert pool["activeAccounts"] == 1
        assert pool["routableAccounts"] == 1 + pool["reauthRoutableAccounts"]
        assert pool["autologinCoverage"] == "read_error"
        assert [key for key in pool if key.startswith("autologin")] == ["autologinCoverage"]
        assert "missingSigninCredentialsAccounts" not in pool
        assert "private-test-marker" not in response.text and str(tmp_path) not in response.text
    assert broken.read_text(encoding="utf-8") == "private-test-marker"
    broken.unlink()
    assert (await async_client.get(path)).json()["summary"]["pool"]["autologinCoverage"] == "read_error"
    await prepare_read_snapshot(path)
    recovered = (await async_client.get(path)).json()
    assert recovered["snapshot"]["generation"] > response.json()["snapshot"]["generation"]
    pool = recovered["summary"]["pool"]
    assert pool["autologinCoverage"] == "measured"
    assert pool["missingSigninCredentialsAccounts"] == 2
    assert pool["autologinReadyAccounts"] == pool["autologinStoppedAccounts"] == pool["autologinPendingAccounts"] == 0
    assert pool["autologinAttentionAccounts"] == 0
    assert pool["autologinNeedsActionAccounts"] == pool["autologinErrorAccounts"] == 0
    async with SessionLocal() as session:
        viewer = await SnapshotReader(session).dashboard(timeframe="7d", redact_identity=True)
    summary, accounts = viewer["summary"], viewer["accounts"]
    assert isinstance(summary, dict) and summary["pool"] == pool
    assert isinstance(accounts, list) and len(accounts) == 3
    assert all(isinstance(row, dict) and row["email"] != "working@example.org" for row in accounts)
    assert not list(store.root.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize("first_read_fails", [False, True])
async def test_dashboard_periods_share_one_signin_measurement(
    async_client, db_setup, tmp_path, monkeypatch, first_read_fails
):
    import threading

    from app.core.config.settings import get_settings
    from app.modules.autologin.local.store import LocalAutologinStore
    from app.modules.autologin.relogin import MetisAccountView, auto_relogin_coverage

    store = LocalAutologinStore(tmp_path / "overview", TokenEncryptor())
    monkeypatch.setattr(get_settings(), "autologin_backend", "internal")
    async with SessionLocal() as session, session.begin():
        session.add(_make_account("current", "current@example.org", status=AccountStatus.REAUTH_REQUIRED))
        session.add(_make_account("working", "working@example.org"))
    record = store.create_account("fixture")
    store.set_account_email(record, "current@example.org")
    store.save_state(record, state="parked", step="email_code")
    caller = threading.get_ident()
    readers = []

    def observe(views):
        readers.append(threading.get_ident())
        assert len(views) == 2 and all(isinstance(view, MetisAccountView) for view in views)
        if first_read_fails and len(readers) == 1:
            raise OSError("temporary test error")
        result = auto_relogin_coverage(views, store=store)
        store.save_state(record, state="idle", step=None)
        return result

    monkeypatch.setattr("app.modules.dashboard.service.auto_relogin_coverage", observe)
    path = "/api/dashboard/overview"
    for generation in (1, 2):
        await prepare_read_snapshot(path)
        periods = []
        for timeframe, buckets in (("1d", 24), ("7d", 28), ("30d", 30)):
            response = await async_client.get(path, params={"timeframe": timeframe})
            assert response.status_code == 200
            body = response.json()
            assert body["timeframe"]["key"] == timeframe
            assert len(body["trends"]["requests"]) == buckets
            periods.append((body["summary"]["pool"], body["accounts"], body["windows"], body["lastSyncAt"]))
        assert periods[0] == periods[1] == periods[2]
        assert len(readers) == generation and caller not in readers
        pool = periods[0][0]
        assert pool["reauthRequiredAccounts"] == 1
        if first_read_fails and generation == 1:
            assert pool["autologinCoverage"] == "read_error"
        else:
            assert pool["autologinCoverage"] == "measured"
            stopped = int(first_read_fails or generation == 1)
            assert pool["autologinStoppedAccounts"] == stopped
            assert pool["missingSigninCredentialsAccounts"] == 1 - stopped
    assert not store.queue_items()


@pytest.mark.asyncio
async def test_dashboard_keeps_partial_legacy_signin_fields(async_client, db_setup, monkeypatch):
    from app.modules.read_snapshots import scheduler

    collect = scheduler.dashboard_snapshot

    async def legacy_dashboard(session):
        snapshot = await collect(session)
        overviews = snapshot["overviews"]
        assert isinstance(overviews, dict)
        overview = overviews["7d"]
        assert isinstance(overview, dict)
        summary = overview["summary"]
        assert isinstance(summary, dict)
        pool = summary["pool"]
        assert isinstance(pool, dict)
        for key in list(pool):
            if key.startswith(("autologin", "missingSignin")):
                del pool[key]
        pool["autologinPendingAccounts"] = 0
        return snapshot

    monkeypatch.setattr(scheduler, "dashboard_snapshot", legacy_dashboard)
    path = "/api/dashboard/overview"
    await prepare_read_snapshot(path)
    response = await async_client.get(path)
    assert response.status_code == 200
    pool = response.json()["summary"]["pool"]
    assert {key: value for key, value in pool.items() if key.startswith(("autologin", "missingSignin"))} == {
        "autologinPendingAccounts": 0
    }


@pytest.mark.asyncio
async def test_dashboard_pool_counts_grok_rejected_grant(async_client, db_setup):
    now = utcnow()
    async with SessionLocal() as session:
        session.add(
            ProviderAccount(
                provider_key="grok",
                account_key="active-but-rejected",
                state="active",
                access_token_encrypted=b"encrypted",
                last_refresh=now,
            )
        )
        session.add(
            ProviderAccountModelSync(
                provider_key="grok",
                account_key="active-but-rejected",
                attempt_id="attempt-1",
                attempted_at=now,
                status="reauth_required",
                grant_refreshed_at=now,
            )
        )
        await session.commit()

    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview?timeframe=1d")

    assert response.status_code == 200
    assert response.json()["summary"]["pool"]["grokReauthRequiredAccounts"] == 1


@pytest.mark.asyncio
async def test_dashboard_matches_grok_setup_when_configured_grant_expires(async_client, db_setup, monkeypatch):
    now = utcnow().replace(microsecond=0)
    refreshed = now - timedelta(hours=6)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: now)
    monkeypatch.setattr("app.modules.model_sources.grok_onboarding.utcnow", lambda: now)
    async with SessionLocal() as session, session.begin():
        session.add(
            ProviderAccount(
                provider_key="grok",
                account_key="configured-before-expiry",
                state="active",
                access_token_encrypted=b"encrypted",
                last_refresh=refreshed,
                access_expires_at=now,
            )
        )
        session.add(
            ProviderAccountModelSync(
                provider_key="grok",
                account_key="configured-before-expiry",
                attempt_id="successful-discovery",
                attempted_at=refreshed,
                last_success_at=refreshed,
                status="configured",
                grant_refreshed_at=refreshed,
            )
        )

    listing = await async_client.get("/api/provider-accounts?provider=grok")
    assert listing.status_code == 200
    (account,) = listing.json()["accounts"]
    assert account["state"] == "active" and account["sourceSetup"]["status"] == "reauth_required"
    await prepare_read_snapshot("/api/dashboard/overview")
    for timeframe in ("1d", "7d", "30d"):
        response = await async_client.get("/api/dashboard/overview", params={"timeframe": timeframe})
        assert response.status_code == 200
        pool = response.json()["summary"]["pool"]
        assert pool["grokReauthRequiredAccounts"] == 1
        assert pool["reauthRequiredAccounts"] == 0
        assert "configured-before-expiry" not in response.text


@pytest.mark.asyncio
async def test_grok_pool_matches_current_rejections_in_account_list(async_client, db_setup, monkeypatch):
    now = utcnow().replace(microsecond=0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: now)
    monkeypatch.setattr("app.modules.model_sources.grok_onboarding.utcnow", lambda: now)
    refreshed = now - timedelta(minutes=5)
    async with SessionLocal() as session, session.begin():
        for key, state, offset in (
            ("before-refresh", "active", -1),
            ("at-refresh", "active", 0),
            ("after-refresh", "active", 1),
            ("paused", "paused", 1),
            ("retired", "retired", 1),
            ("banned", "banned", 1),
            ("lifecycle", "reauth_required", -1),
        ):
            session.add(
                ProviderAccount(
                    provider_key="grok",
                    account_key=key,
                    state=state,
                    access_token_encrypted=b"encrypted",
                    last_refresh=refreshed,
                )
            )
            session.add(
                ProviderAccountModelSync(
                    provider_key="grok",
                    account_key=key,
                    attempt_id=key,
                    attempted_at=refreshed + timedelta(seconds=offset),
                    status="reauth_required",
                    grant_refreshed_at=None,
                )
            )
    listing = await async_client.get("/api/provider-accounts?provider=grok")
    assert listing.status_code == 200
    current = {
        row["accountKey"] for row in listing.json()["accounts"] if row["sourceSetup"]["status"] == "reauth_required"
    }
    assert current == {"at-refresh", "after-refresh", "lifecycle"}
    await prepare_read_snapshot("/api/dashboard/overview")
    overview = await async_client.get("/api/dashboard/overview")
    assert overview.status_code == 200
    assert overview.json()["summary"]["pool"]["grokReauthRequiredAccounts"] == len(current)


@pytest.mark.asyncio
async def test_grok_expiry_count_is_scoped_and_deduplicated(async_client, db_setup, monkeypatch):
    now = utcnow().replace(microsecond=0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: now)
    before = now - timedelta(seconds=1)
    after = now + timedelta(seconds=1)
    async with SessionLocal() as session, session.begin():
        for provider, key, state, expiry in (
            ("grok", "expired", "active", before),
            ("grok", "rejected-and-expired", "active", before),
            ("grok", "lifecycle", "reauth_required", None),
            ("grok", "future", "active", after),
            ("grok", "unknown", "active", None),
            ("grok", "manual-pause", "paused", before),
            ("grok", "retired", "retired", before),
            ("cursor", "unrelated", "active", before),
        ):
            session.add(
                ProviderAccount(
                    provider_key=provider,
                    account_key=key,
                    state=state,
                    access_token_encrypted=b"encrypted",
                    last_refresh=before,
                    access_expires_at=expiry,
                )
            )
        session.add(
            ProviderAccountModelSync(
                provider_key="grok",
                account_key="rejected-and-expired",
                attempt_id="rejected",
                attempted_at=now,
                status="reauth_required",
                grant_refreshed_at=before,
            )
        )

    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview")
    assert response.status_code == 200
    assert response.json()["summary"]["pool"]["grokReauthRequiredAccounts"] == 3

    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: after)
    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview")
    assert response.status_code == 200
    assert response.json()["summary"]["pool"]["grokReauthRequiredAccounts"] == 4


@pytest.mark.asyncio
async def test_dashboard_overview_combines_data(async_client, db_setup):
    now = utcnow().replace(microsecond=0)
    primary_time = now - timedelta(minutes=5)
    secondary_time = now - timedelta(minutes=2)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)
        logs_repo = RequestLogsRepository(session)

        await accounts_repo.upsert(_make_account("acc_dash", "dash@example.com"))
        await usage_repo.add_entry(
            "acc_dash",
            20.0,
            window="primary",
            recorded_at=primary_time,
        )
        await usage_repo.add_entry(
            "acc_dash",
            40.0,
            window="secondary",
            recorded_at=secondary_time,
        )
        await logs_repo.add_log(
            account_id="acc_dash",
            request_id="req_dash_1",
            model="gpt-5.1",
            input_tokens=100,
            output_tokens=50,
            latency_ms=50,
            status="success",
            error_code=None,
            conversation_id="conv-dash",
            requested_at=now - timedelta(minutes=1),
        )

    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview")
    assert response.status_code == 200
    payload = response.json()

    assert payload["accounts"][0]["accountId"] == "acc_dash"
    assert payload["accounts"][0]["capacityCreditsSecondary"] == pytest.approx(7560.0)
    assert payload["accounts"][0]["remainingCreditsSecondary"] == pytest.approx(4536.0)
    assert payload["timeframe"] == {
        "key": "7d",
        "windowMinutes": 10080,
        "bucketSeconds": 21600,
        "bucketCount": 28,
    }
    assert payload["summary"]["primaryWindow"]["capacityCredits"] == pytest.approx(225.0)
    assert payload["summary"]["cost"]["totalUsd"] == pytest.approx(0.000625)
    assert payload["summary"]["metrics"]["requests"] == 1
    assert payload["summary"]["metrics"]["tokens"] == 150
    assert payload["summary"]["metrics"]["cachedInputTokens"] == 0
    assert payload["summary"]["metrics"]["errorRate"] == pytest.approx(0.0)
    assert payload["summary"]["metrics"]["errorCount"] == 0
    assert payload["windows"]["primary"]["windowKey"] == "primary"
    assert payload["windows"]["secondary"]["windowKey"] == "secondary"
    assert "requestLogs" not in payload
    assert payload["lastSyncAt"] == secondary_time.isoformat() + "Z"

    # Verify trends are present and have 28 data points each
    assert "trends" in payload
    trends = payload["trends"]
    assert len(trends["requests"]) == 28
    assert len(trends["tokens"]) == 28
    assert len(trends["cost"]) == 28
    assert len(trends["errorRate"]) == 28
    assert len(trends["conversations"]) == 28

    # At least one trend point should have non-zero request count
    request_values = [p["v"] for p in trends["requests"]]
    assert any(v > 0 for v in request_values)
    conversation_values = [p["v"] for p in trends["conversations"]]
    assert any(v > 0 for v in conversation_values)


@pytest.mark.asyncio
async def test_dashboard_overview_carries_weekly_runway_fields_and_attribution(
    async_client,
    db_setup,
    monkeypatch: pytest.MonkeyPatch,
):
    fixed_now = datetime(2026, 8, 17, 12, 0, 0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: fixed_now)
    reset_at = int(naive_utc_to_epoch(fixed_now + timedelta(hours=4)))

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)
        await accounts_repo.upsert(_make_account("acc-runway", "runway@example.com", plan_type="pro"))
        for minutes_ago, used_percent in (
            (170, 70.0),
            (130, 80.0),
            (110, 80.0),
            (70, 90.0),
            (50, 90.0),
            (1, 95.0),
        ):
            await usage_repo.add_entry(
                "acc-runway",
                used_percent,
                window="secondary",
                window_minutes=10_080,
                reset_at=reset_at,
                recorded_at=fixed_now - timedelta(minutes=minutes_ago),
            )
        session.add(ApiKey(id="key-runway", name="Runway key", key_hash="hash-runway", key_prefix="run"))
        session.add(
            RequestLog(
                account_id="acc-runway",
                api_key_id="key-runway",
                request_id="runway-request",
                requested_at=fixed_now - timedelta(minutes=10),
                model="gpt-5.1",
                status="success",
                input_tokens=100,
                output_tokens=25,
                reasoning_tokens=10,
                cached_input_tokens=20,
            )
        )
        await session.commit()

    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview")

    assert response.status_code == 200
    pace = response.json()["weeklyCreditPace"]
    assert pace is not None
    assert pace["headroomPercent"] == pytest.approx(5.0)
    assert pace["headroomCredits"] == pytest.approx(2_520.0)
    assert pace["burnRateRecentCreditsPerHour"] == pytest.approx(4_473.3727810651)
    assert pace["depletionEtaHours"] == pytest.approx(0.5633333333)
    assert pace["nextReliefInHours"] == pytest.approx(4.0)
    assert pace["nextReliefCredits"] == pytest.approx(47_880.0)
    assert pace["runwayStatus"] == "runs_dry"
    assert pace["status"] == "danger"
    assert pace["saturatedAccountCount"] == 0
    assert pace["addProAccounts"] is None
    assert len(pace["resetEvents"]) == 1
    assert pace["topApiKeys"] == [
        {
            "apiKeyId": "key-runway",
            "name": "Runway key",
            "requests": 1,
            "billableTokens": 125,
            "cachedTokens": 20,
            "dominantModel": "gpt-5.1",
        }
    ]
    assert pace["scheduledUsedPercent"] == pytest.approx(97.619, abs=0.01)


@pytest.mark.asyncio
async def test_dashboard_overview_omits_weekly_pace_value_without_weekly_data(
    async_client,
    db_setup,
):
    async with SessionLocal() as session:
        await AccountsRepository(session).upsert(_make_account("acc-no-weekly", "no-weekly@example.com"))

    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview")

    assert response.status_code == 200
    assert response.json()["weeklyCreditPace"] is None


@pytest.mark.asyncio
async def test_dashboard_overview_counts_distinct_nonblank_conversations_in_timeframe(
    async_client,
    db_setup,
    monkeypatch: pytest.MonkeyPatch,
):
    now = datetime(2026, 4, 3, 10, 37, 0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: now)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        await accounts_repo.upsert(_make_account("acc_dash_conversations", "dash-conversations@example.com"))
        session.add_all(
            [
                RequestLog(
                    account_id="acc_dash_conversations",
                    request_id="dash-conversation-1",
                    requested_at=now - timedelta(minutes=5),
                    model="gpt-5.1",
                    status="success",
                    conversation_id="conv-a",
                ),
                RequestLog(
                    account_id="acc_dash_conversations",
                    request_id="dash-conversation-2",
                    requested_at=now - timedelta(minutes=4),
                    model="gpt-5.1",
                    status="success",
                    conversation_id="conv-a",
                ),
                RequestLog(
                    account_id="acc_dash_conversations",
                    request_id="dash-conversation-3",
                    requested_at=now - timedelta(minutes=3),
                    model="gpt-5.1",
                    status="success",
                    conversation_id="conv-b",
                ),
                RequestLog(
                    account_id="acc_dash_conversations",
                    request_id="dash-conversation-repeat-other-bucket",
                    requested_at=now - timedelta(hours=1, minutes=5),
                    model="gpt-5.1",
                    status="success",
                    conversation_id="conv-a",
                ),
                RequestLog(
                    account_id="acc_dash_conversations",
                    request_id="dash-conversation-null",
                    requested_at=now - timedelta(minutes=2),
                    model="gpt-5.1",
                    status="success",
                    conversation_id=None,
                ),
                RequestLog(
                    account_id="acc_dash_conversations",
                    request_id="dash-conversation-empty",
                    requested_at=now - timedelta(minutes=1),
                    model="gpt-5.1",
                    status="success",
                    conversation_id="",
                ),
                RequestLog(
                    account_id="acc_dash_conversations",
                    request_id="dash-conversation-whitespace",
                    requested_at=now,
                    model="gpt-5.1",
                    status="success",
                    conversation_id="   ",
                ),
                RequestLog(
                    account_id="acc_dash_conversations",
                    request_id="dash-conversation-tab",
                    requested_at=now,
                    model="gpt-5.1",
                    status="success",
                    conversation_id="\t",
                ),
                RequestLog(
                    account_id="acc_dash_conversations",
                    request_id="dash-conversation-newline",
                    requested_at=now,
                    model="gpt-5.1",
                    status="success",
                    conversation_id="\n",
                ),
                RequestLog(
                    account_id="acc_dash_conversations",
                    request_id="dash-conversation-warmup",
                    requested_at=now - timedelta(minutes=1),
                    model="gpt-5.1",
                    status="success",
                    request_kind="warmup",
                    conversation_id="conv-warmup",
                ),
                RequestLog(
                    account_id="acc_dash_conversations",
                    request_id="dash-conversation-old",
                    requested_at=now - timedelta(days=2),
                    model="gpt-5.1",
                    status="success",
                    conversation_id="conv-old",
                ),
            ]
        )
        await session.commit()

    await prepare_read_snapshot("/api/dashboard/overview?timeframe=1d")
    response = await async_client.get("/api/dashboard/overview?timeframe=1d")

    assert response.status_code == 200
    payload = response.json()
    assert payload["summary"]["metrics"]["conversations"] == 2
    assert payload["summary"]["metrics"]["conversationRequests"] == 4

    populated_conversation_values = [point["v"] for point in payload["trends"]["conversations"] if point["v"] > 0]
    assert populated_conversation_values == [1.0, 2.0]
    assert max(populated_conversation_values) == 2.0
    assert sum(point["v"] for point in payload["trends"]["conversations"]) == 3.0


@pytest.mark.asyncio
async def test_conversation_list_agrees_with_dashboard_activity_window(
    async_client,
    db_setup,
    monkeypatch: pytest.MonkeyPatch,
):
    now = utcnow().replace(microsecond=0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: now)
    since = now - timedelta(days=1)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        await accounts_repo.upsert(_make_account("acc_conversation_window", "conversation-window@example.com"))
        session.add_all(
            [
                RequestLog(
                    account_id="acc_conversation_window",
                    request_id="conversation-window-old",
                    requested_at=now - timedelta(days=2),
                    model="gpt-5.1",
                    status="success",
                    conversation_id="conv-a",
                ),
                RequestLog(
                    account_id="acc_conversation_window",
                    request_id="conversation-window-active",
                    requested_at=now - timedelta(hours=1),
                    model="gpt-5.1",
                    status="success",
                    conversation_id="conv-a",
                ),
                RequestLog(
                    account_id="acc_conversation_window",
                    request_id="conversation-window-outside",
                    requested_at=now - timedelta(days=2),
                    model="gpt-5.1",
                    status="success",
                    conversation_id="conv-b",
                ),
                RequestLog(
                    account_id="acc_conversation_window",
                    request_id="conversation-window-deleted",
                    requested_at=now - timedelta(hours=2),
                    model="gpt-5.1",
                    status="success",
                    conversation_id="conv-deleted",
                    deleted_at=now - timedelta(hours=1),
                ),
            ]
        )
        await session.commit()

    conversations_response = await async_client.get("/api/conversations", params={"since": since.isoformat()})
    await prepare_read_snapshot("/api/dashboard/overview?timeframe=1d")
    dashboard_response = await async_client.get("/api/dashboard/overview?timeframe=1d")

    assert conversations_response.status_code == 200
    assert dashboard_response.status_code == 200
    conversations = conversations_response.json()
    dashboard = dashboard_response.json()
    assert [row["conversationId"] for row in conversations["conversations"]] == ["conv-a"]
    assert conversations["total"] == 1
    assert dashboard["summary"]["metrics"]["conversations"] == 1
    assert dashboard["summary"]["metrics"]["conversationRequests"] == 1
    assert sum(point["v"] for point in dashboard["trends"]["conversations"]) == 1.0


@pytest.mark.asyncio
async def test_dashboard_overview_metrics_keep_soft_deleted_request_logs(async_client, db_setup):
    now = utcnow().replace(microsecond=0)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        logs_repo = RequestLogsRepository(session)
        await accounts_repo.upsert(_make_account("acc_dash_deleted", "dash-deleted@example.com"))
        await logs_repo.add_log(
            account_id="acc_dash_deleted",
            request_id="req_dash_deleted_1",
            model="gpt-5.1",
            input_tokens=40,
            output_tokens=10,
            latency_ms=40,
            status="success",
            error_code=None,
            requested_at=now - timedelta(minutes=2),
        )

    delete_response = await async_client.delete("/api/accounts/acc_dash_deleted")
    assert delete_response.status_code == 200

    await prepare_read_snapshot("/api/dashboard/overview")
    overview = await async_client.get("/api/dashboard/overview")
    assert overview.status_code == 200
    payload = overview.json()

    assert payload["accounts"] == []
    assert payload["summary"]["metrics"]["requests"] == 1
    assert payload["summary"]["metrics"]["tokens"] == 50
    request_values = [point["v"] for point in payload["trends"]["requests"]]
    assert any(value > 0 for value in request_values)


@pytest.mark.asyncio
async def test_dashboard_overview_maps_weekly_only_primary_to_secondary(async_client, db_setup):
    now = utcnow().replace(microsecond=0)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)

        await accounts_repo.upsert(_make_account("acc_plus", "plus@example.com", plan_type="plus"))
        await accounts_repo.upsert(_make_account("acc_free", "free@example.com", plan_type="free"))

        await usage_repo.add_entry(
            "acc_plus",
            20.0,
            window="primary",
            window_minutes=300,
            recorded_at=now - timedelta(minutes=2),
        )
        await usage_repo.add_entry(
            "acc_free",
            20.0,
            window="primary",
            window_minutes=10080,
            recorded_at=now - timedelta(minutes=1),
        )
        await usage_repo.add_entry(
            "acc_plus",
            40.0,
            window="secondary",
            window_minutes=10080,
            recorded_at=now - timedelta(minutes=1),
        )

    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview")
    assert response.status_code == 200
    payload = response.json()

    accounts = {item["accountId"]: item for item in payload["accounts"]}

    assert payload["summary"]["primaryWindow"]["windowMinutes"] == 300
    assert payload["windows"]["primary"]["windowMinutes"] == 300
    assert payload["summary"]["secondaryWindow"]["windowMinutes"] == 10080
    assert accounts["acc_free"]["windowMinutesPrimary"] is None
    assert accounts["acc_free"]["windowMinutesSecondary"] == 10080
    assert accounts["acc_free"]["usage"]["secondaryRemainingPercent"] == pytest.approx(80.0)


@pytest.mark.asyncio
async def test_dashboard_overview_weekly_primary_beats_no_data_secondary_placeholder(async_client, db_setup):
    # Regression: upstream reports the weekly window in the primary slot and an
    # empty no-data secondary placeholder (used_percent=0, no window duration, no
    # reset). Both rows are written milliseconds apart in the same fetch. Before
    # the data-aware tiebreak, the sub-second younger placeholder won and the
    # dashboard weekly remaining jumped to 100%. The real weekly used_percent
    # must drive the secondary remaining percent instead.
    now = utcnow().replace(microsecond=0)
    reset_at = int(naive_utc_to_epoch(now + timedelta(days=2)))

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)

        await accounts_repo.upsert(_make_account("acc_weekly_placeholder", "weekly-placeholder@example.com"))

        # Real weekly window reported in the primary slot.
        await usage_repo.add_entry(
            "acc_weekly_placeholder",
            74.0,
            window="primary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=now - timedelta(milliseconds=13),
        )
        # Empty secondary placeholder written ~13ms later in the same fetch.
        await usage_repo.add_entry(
            "acc_weekly_placeholder",
            0.0,
            window="secondary",
            window_minutes=0,
            reset_at=None,
            recorded_at=now,
        )

    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview")
    assert response.status_code == 200
    payload = response.json()

    account = payload["accounts"][0]
    # The weekly primary row (74% used) must be remapped onto the secondary
    # slot, not the no-data placeholder (0% used -> 100% remaining).
    assert account["windowMinutesPrimary"] is None
    assert account["windowMinutesSecondary"] == 10080
    assert account["usage"]["secondaryRemainingPercent"] == pytest.approx(26.0)
    assert account["remainingCreditsSecondary"] == pytest.approx(7560.0 * 0.26)


@pytest.mark.asyncio
async def test_dashboard_overview_exposes_monthly_only_free_account(async_client, db_setup):
    now = utcnow().replace(microsecond=0)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)

        await accounts_repo.upsert(_make_account("acc_free_monthly", "free-monthly@example.com", plan_type="free"))
        await usage_repo.add_entry(
            "acc_free_monthly",
            20.0,
            window="monthly",
            window_minutes=43200,
            recorded_at=now - timedelta(minutes=1),
        )

    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview")
    assert response.status_code == 200
    payload = response.json()

    accounts = {item["accountId"]: item for item in payload["accounts"]}
    account = accounts["acc_free_monthly"]
    assert payload["lastSyncAt"] == (now - timedelta(minutes=1)).isoformat() + "Z"
    assert account["usage"]["monthlyRemainingPercent"] == pytest.approx(80.0)
    assert account["windowMinutesPrimary"] is None
    assert account["windowMinutesSecondary"] is None
    assert account["windowMinutesMonthly"] == 43200


@pytest.mark.asyncio
async def test_dashboard_overview_derives_quota_status_from_current_weekly_usage(async_client, db_setup):
    now = utcnow().replace(microsecond=0)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)

        await accounts_repo.upsert(_make_account("acc_weekly_full", "weekly-full@example.com"))
        await usage_repo.add_entry(
            "acc_weekly_full",
            5.0,
            window="primary",
            window_minutes=300,
            recorded_at=now - timedelta(minutes=2),
        )
        await usage_repo.add_entry(
            "acc_weekly_full",
            100.0,
            window="secondary",
            window_minutes=10080,
            reset_at=int(naive_utc_to_epoch(now + timedelta(days=2))),
            recorded_at=now - timedelta(minutes=1),
        )

    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview")
    assert response.status_code == 200
    payload = response.json()

    accounts = {item["accountId"]: item for item in payload["accounts"]}
    account = accounts["acc_weekly_full"]
    assert account["status"] == "quota_exceeded"
    assert account["usage"]["primaryRemainingPercent"] == pytest.approx(95.0)
    assert account["usage"]["secondaryRemainingPercent"] == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_dashboard_overview_counts_prolite_capacity(async_client, db_setup):
    now = utcnow().replace(microsecond=0)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)

        await accounts_repo.upsert(_make_account("acc_prolite", "prolite@example.com", plan_type="prolite"))
        await usage_repo.add_entry(
            "acc_prolite",
            0.0,
            window="primary",
            window_minutes=300,
            recorded_at=now - timedelta(minutes=2),
        )
        await usage_repo.add_entry(
            "acc_prolite",
            0.0,
            window="secondary",
            window_minutes=10080,
            recorded_at=now - timedelta(minutes=1),
        )

    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview")
    assert response.status_code == 200
    payload = response.json()
    account = payload["accounts"][0]

    assert account["planType"] == "prolite"
    assert account["capacityCreditsPrimary"] == pytest.approx(1125.0)
    assert account["remainingCreditsPrimary"] == pytest.approx(1125.0)
    assert account["capacityCreditsSecondary"] == pytest.approx(37800.0)
    assert account["remainingCreditsSecondary"] == pytest.approx(37800.0)
    assert payload["summary"]["primaryWindow"]["capacityCredits"] == pytest.approx(1125.0)
    assert payload["summary"]["primaryWindow"]["remainingCredits"] == pytest.approx(1125.0)
    assert payload["summary"]["secondaryWindow"]["capacityCredits"] == pytest.approx(37800.0)
    assert payload["summary"]["secondaryWindow"]["remainingCredits"] == pytest.approx(37800.0)


@pytest.mark.asyncio
async def test_dashboard_overview_counts_promax_capacity(async_client, db_setup):
    now = utcnow().replace(microsecond=0)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)

        await accounts_repo.upsert(_make_account("acc_promax", "promax@example.com", plan_type="promax"))
        await usage_repo.add_entry(
            "acc_promax",
            0.0,
            window="primary",
            window_minutes=300,
            recorded_at=now - timedelta(minutes=2),
        )
        await usage_repo.add_entry(
            "acc_promax",
            0.0,
            window="secondary",
            window_minutes=10080,
            recorded_at=now - timedelta(minutes=1),
        )

    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview")
    assert response.status_code == 200
    payload = response.json()
    account = payload["accounts"][0]

    assert account["planType"] == "promax"
    assert account["capacityCreditsPrimary"] == pytest.approx(1500.0)
    assert account["remainingCreditsPrimary"] == pytest.approx(1500.0)
    assert account["capacityCreditsSecondary"] == pytest.approx(50400.0)
    assert account["remainingCreditsSecondary"] == pytest.approx(50400.0)
    assert payload["summary"]["primaryWindow"]["capacityCredits"] == pytest.approx(1500.0)
    assert payload["summary"]["secondaryWindow"]["capacityCredits"] == pytest.approx(50400.0)


@pytest.mark.asyncio
async def test_dashboard_projections_weekly_credit_pace_excludes_inactive_and_stale_accounts(
    async_client,
    db_setup,
    monkeypatch: pytest.MonkeyPatch,
):
    fixed_now = datetime(2026, 5, 18, 12, 0, 0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: fixed_now)
    reset_at = int(naive_utc_to_epoch(fixed_now + timedelta(days=4)))

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)

        await accounts_repo.upsert(_make_account("acc_active_fresh", "fresh@example.com", plan_type="pro"))
        await accounts_repo.upsert(
            _make_account(
                "acc_quota_exceeded_fresh",
                "quota@example.com",
                plan_type="pro",
                status=AccountStatus.QUOTA_EXCEEDED,
            )
        )
        await accounts_repo.upsert(_make_account("acc_active_stale", "stale@example.com", plan_type="pro"))
        await accounts_repo.upsert(
            _make_account(
                "acc_inactive_fresh",
                "inactive@example.com",
                plan_type="pro",
                status=AccountStatus.DEACTIVATED,
            )
        )
        await accounts_repo.upsert(
            _make_account(
                "acc_reauth_fresh",
                "reauth@example.com",
                plan_type="pro",
                status=AccountStatus.REAUTH_REQUIRED,
            )
        )

        await usage_repo.add_entry(
            "acc_active_fresh",
            20.0,
            window="secondary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=fixed_now - timedelta(minutes=1),
        )
        await usage_repo.add_entry(
            "acc_quota_exceeded_fresh",
            100.0,
            window="secondary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=fixed_now - timedelta(minutes=1),
        )
        await usage_repo.add_entry(
            "acc_active_stale",
            80.0,
            window="secondary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=fixed_now - timedelta(minutes=10),
        )
        await usage_repo.add_entry(
            "acc_inactive_fresh",
            90.0,
            window="secondary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=fixed_now - timedelta(minutes=1),
        )
        await usage_repo.add_entry(
            "acc_reauth_fresh",
            100.0,
            window="secondary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=fixed_now - timedelta(minutes=1),
        )

    await prepare_read_snapshot("/api/dashboard/projections")
    response = await async_client.get("/api/dashboard/projections")
    assert response.status_code == 200
    payload = response.json()

    pace = payload["weeklyCreditPace"]
    assert pace["accountCount"] == 3
    assert pace["staleAccountCount"] == 1
    assert pace["inactiveAccountCount"] == 1
    assert pace["totalFullCredits"] == pytest.approx(151_200.0)
    assert pace["actualUsedPercent"] == pytest.approx(73.333, abs=0.01)
    assert pace["scheduledUsedPercent"] == pytest.approx(42.857, abs=0.01)
    assert pace["scheduleGapCredits"] == pytest.approx(46_080.0, abs=1.0)
    # No account has two fresh samples, so burn is unmeasured and headroom is
    # ~26.7%: the runway verdict is safe, which maps to legacy on_track.
    assert pace["runwayStatus"] == "safe"
    assert pace["status"] == "on_track"


@pytest.mark.asyncio
async def test_dashboard_projections_weekly_credit_pace_forecast_uses_recent_slope_not_full_window_average(
    async_client,
    db_setup,
    monkeypatch: pytest.MonkeyPatch,
):
    fixed_now = datetime(2026, 5, 18, 12, 0, 0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: fixed_now)
    reset_at = int(naive_utc_to_epoch(fixed_now + timedelta(days=5, hours=18)))

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)

        await accounts_repo.upsert(_make_account("acc_recent_flat", "flat@example.com", plan_type="pro"))
        await usage_repo.add_entry(
            "acc_recent_flat",
            0.0,
            window="secondary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=fixed_now - timedelta(days=1),
        )
        await usage_repo.add_entry(
            "acc_recent_flat",
            24.0,
            window="secondary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=fixed_now - timedelta(hours=3),
        )
        await usage_repo.add_entry(
            "acc_recent_flat",
            24.0,
            window="secondary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=fixed_now - timedelta(minutes=1),
        )

    await prepare_read_snapshot("/api/dashboard/projections")
    response = await async_client.get("/api/dashboard/projections")
    assert response.status_code == 200
    payload = response.json()

    pace = payload["weeklyCreditPace"]
    assert pace["accountCount"] == 1
    assert pace["actualUsedPercent"] == pytest.approx(24.0)
    assert pace["scheduledUsedPercent"] == pytest.approx(17.857, abs=0.01)
    assert pace["scheduleGapCredits"] == pytest.approx(3_096.0, abs=1.0)
    assert pace["projectedShortfallCredits"] == 0
    assert pace["forecastBurnRateCreditsPerHour"] == pytest.approx(0.0)
    assert pace["paceMultiplier"] == pytest.approx(0.0)
    assert pace["pauseForBreakEvenHours"] is None
    assert pace["status"] == "on_track"


@pytest.mark.asyncio
async def test_dashboard_projections_weekly_credit_pace_smooths_displayed_gap(
    async_client,
    db_setup,
    monkeypatch: pytest.MonkeyPatch,
):
    fixed_now = datetime(2026, 5, 18, 12, 0, 0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: fixed_now)
    reset_at = int(naive_utc_to_epoch(fixed_now + timedelta(days=5, hours=18)))

    settings_response = await async_client.put("/api/settings", json={"weeklyPaceSmoothingMinutes": 240})
    assert settings_response.status_code == 200

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)

        await accounts_repo.upsert(_make_account("acc_smoothed", "smoothed@example.com", plan_type="pro"))
        await usage_repo.add_entry(
            "acc_smoothed",
            0.0,
            window="secondary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=fixed_now - timedelta(hours=3),
        )
        await usage_repo.add_entry(
            "acc_smoothed",
            24.0,
            window="secondary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=fixed_now - timedelta(minutes=1),
        )

    await prepare_read_snapshot("/api/dashboard/projections")
    response = await async_client.get("/api/dashboard/projections")
    assert response.status_code == 200
    payload = response.json()

    pace = payload["weeklyCreditPace"]
    assert pace["paceGapSmoothingMinutes"] == 240
    assert pace["actualUsedPercent"] == pytest.approx(24.0)
    assert pace["deltaPercent"] == pytest.approx(6.142, abs=0.01)
    assert pace["scheduleGapCredits"] == pytest.approx(3_096.0, abs=1.0)
    assert pace["smoothedDeltaPercent"] == pytest.approx(-5.857, abs=0.01)
    assert pace["smoothedScheduleGapCredits"] == 0


@pytest.mark.asyncio
async def test_dashboard_projections_weekly_credit_pace_smoothing_resets_with_quota_window(
    async_client,
    db_setup,
    monkeypatch: pytest.MonkeyPatch,
):
    fixed_now = datetime(2026, 5, 18, 12, 0, 0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: fixed_now)
    previous_reset_at = int(naive_utc_to_epoch(fixed_now - timedelta(minutes=5)))
    current_reset_at = int(naive_utc_to_epoch(fixed_now + timedelta(days=7)))

    settings_response = await async_client.put("/api/settings", json={"weeklyPaceSmoothingMinutes": 15})
    assert settings_response.status_code == 200

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)

        await accounts_repo.upsert(_make_account("acc_reset_smooth", "reset-smooth@example.com", plan_type="pro"))
        await usage_repo.add_entry(
            "acc_reset_smooth",
            99.0,
            window="secondary",
            window_minutes=10080,
            reset_at=previous_reset_at,
            recorded_at=fixed_now - timedelta(minutes=10),
        )
        await usage_repo.add_entry(
            "acc_reset_smooth",
            0.0,
            window="secondary",
            window_minutes=10080,
            reset_at=current_reset_at,
            recorded_at=fixed_now - timedelta(minutes=1),
        )

    await prepare_read_snapshot("/api/dashboard/projections")
    response = await async_client.get("/api/dashboard/projections")
    assert response.status_code == 200
    payload = response.json()

    pace = payload["weeklyCreditPace"]
    assert pace["actualUsedPercent"] == pytest.approx(0.0)
    assert pace["smoothedDeltaPercent"] == pytest.approx(pace["deltaPercent"])
    assert pace["smoothedScheduleGapCredits"] == 0
    assert pace["status"] == "on_track"


@pytest.mark.asyncio
async def test_dashboard_projections_weekly_credit_pace_uses_configured_working_days(
    async_client,
    db_setup,
    monkeypatch: pytest.MonkeyPatch,
):
    fixed_now = datetime(2026, 5, 24, 12, 0, 0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: fixed_now)
    reset_at = int(naive_utc_to_epoch(datetime(2026, 5, 25, 0, 0, 0)))

    settings_response = await async_client.put("/api/settings", json={"weeklyPaceWorkingDays": "0,1,2,3,4"})
    assert settings_response.status_code == 200

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)

        await accounts_repo.upsert(_make_account("acc_weekdays", "weekdays@example.com", plan_type="pro"))
        await usage_repo.add_entry(
            "acc_weekdays",
            80.0,
            window="secondary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=fixed_now - timedelta(minutes=1),
        )

    await prepare_read_snapshot("/api/dashboard/projections")
    response = await async_client.get("/api/dashboard/projections")
    assert response.status_code == 200
    payload = response.json()

    pace = payload["weeklyCreditPace"]
    assert pace["accountCount"] == 1
    assert pace["actualUsedPercent"] == pytest.approx(80.0)
    assert pace["scheduledUsedPercent"] == pytest.approx(100.0)
    assert pace["scheduleGapCredits"] == 0
    assert pace["status"] == "on_track"


@pytest.mark.asyncio
async def test_dashboard_projections_compute_depletion_from_recent_db_history(async_client, db_setup):
    now = utcnow().replace(microsecond=0)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)

        await accounts_repo.upsert(_make_account("acc_depletion", "depletion@example.com"))
        await usage_repo.add_entry(
            "acc_depletion",
            10.0,
            window="primary",
            window_minutes=60,
            reset_at=int(naive_utc_to_epoch(now + timedelta(minutes=45))),
            recorded_at=now - timedelta(minutes=20),
        )
        await usage_repo.add_entry(
            "acc_depletion",
            35.0,
            window="primary",
            window_minutes=60,
            reset_at=int(naive_utc_to_epoch(now + timedelta(minutes=45))),
            recorded_at=now - timedelta(minutes=5),
        )

    await prepare_read_snapshot("/api/dashboard/projections")
    response = await async_client.get("/api/dashboard/projections")
    assert response.status_code == 200

    payload = response.json()
    assert payload["depletionPrimary"] is not None
    assert 0.0 <= payload["depletionPrimary"]["risk"] <= 1.0
    assert payload["depletionPrimary"]["riskLevel"] in {"safe", "warning", "danger", "critical"}


@pytest.mark.asyncio
async def test_dashboard_projections_weekly_only_depletion_uses_current_stream(async_client, db_setup):
    now = utcnow().replace(microsecond=0)
    reset_at = int(naive_utc_to_epoch(now + timedelta(minutes=30)))

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)

        await accounts_repo.upsert(_make_account("acc_weekly_depletion", "weekly@example.com", plan_type="free"))

        await usage_repo.add_entry(
            "acc_weekly_depletion",
            0.0,
            window="secondary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=now - timedelta(days=6, minutes=2),
        )
        await usage_repo.add_entry(
            "acc_weekly_depletion",
            5.0,
            window="secondary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=now - timedelta(days=6, minutes=1),
        )
        await usage_repo.add_entry(
            "acc_weekly_depletion",
            6.0,
            window="primary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=now - timedelta(minutes=2),
        )
        await usage_repo.add_entry(
            "acc_weekly_depletion",
            7.0,
            window="primary",
            window_minutes=10080,
            reset_at=reset_at,
            recorded_at=now - timedelta(minutes=1),
        )

    await prepare_read_snapshot("/api/dashboard/projections")
    response = await async_client.get("/api/dashboard/projections")
    assert response.status_code == 200

    payload = response.json()
    assert payload["depletionSecondary"] is not None
    assert payload["depletionSecondary"]["risk"] == pytest.approx(0.37, abs=0.02)


def _assert_json_close(actual: object, expected: object, path: str = "$") -> None:
    if isinstance(expected, dict):
        assert isinstance(actual, dict), path
        assert actual.keys() == expected.keys(), path
        for key in expected:
            _assert_json_close(actual[key], expected[key], f"{path}.{key}")
    elif isinstance(expected, list):
        assert isinstance(actual, list) and len(actual) == len(expected), path
        for index, (left, right) in enumerate(zip(actual, expected)):
            _assert_json_close(left, right, f"{path}[{index}]")
    elif isinstance(expected, float) and not isinstance(expected, bool):
        assert actual == pytest.approx(expected, rel=1e-12, abs=1e-12), path
    else:
        assert actual == expected, path


@pytest.mark.asyncio
async def test_dashboard_projections_ewma_tail_cap_matches_uncapped_history(async_client, db_setup, monkeypatch):
    """The projections fetch caps rows older than the equal-weight floor to
    the newest 64 per account. For a dense weekly-only account sourced from
    the primary stream (the production shape) the response must be
    equivalent to the uncapped fetch: exact for the floor-covered weekly
    pace values, within floating-point noise for the EWMA-derived fields."""
    from app.db.models import UsageHistory
    from app.modules.dashboard import service as dashboard_service
    from app.modules.dashboard.repository import DashboardRepository

    now = utcnow().replace(microsecond=0)
    # Freeze the service clock so both responses are computed for the same
    # instant and only the fetched history can differ between them.
    monkeypatch.setattr(dashboard_service, "utcnow", lambda: now)
    fetched_row_counts: list[int] = []
    real_bulk_fetch = DashboardRepository.bulk_usage_history_since

    async def _recording_bulk_fetch(self, *args, **kwargs):
        grouped = await real_bulk_fetch(self, *args, **kwargs)
        fetched_row_counts.append(sum(len(rows) for rows in grouped.values()))
        return grouped

    monkeypatch.setattr(DashboardRepository, "bulk_usage_history_since", _recording_bulk_fetch)
    reset_at = int(naive_utc_to_epoch(now + timedelta(days=2)))

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        await accounts_repo.upsert(_make_account("acc_dense_weekly", "dense@example.com", plan_type="pro"))
        # One row every 10 minutes for 7 days on the primary stream carrying
        # the weekly window: ~1000 rows, far more than the 64-row tail
        # between the 7-day cutoff and the 3h floor.
        rows = []
        used = 3.0
        for index in range(7 * 24 * 6, 0, -1):
            used += 0.04 + 0.03 * ((index * 7919) % 11) / 11.0
            rows.append(
                UsageHistory(
                    account_id="acc_dense_weekly",
                    window="primary",
                    window_minutes=10080,
                    used_percent=round(used, 6),
                    reset_at=reset_at,
                    recorded_at=now - timedelta(minutes=10 * (index - 1) + 1),
                )
            )
        session.add_all(rows)
        await session.commit()

    await prepare_read_snapshot("/api/dashboard/projections")
    capped = await async_client.get("/api/dashboard/projections")
    assert capped.status_code == 200
    capped_payload = capped.json()
    assert capped_payload["depletionSecondary"] is not None
    assert capped_payload["weeklyCreditPace"] is not None
    assert capped_payload["weeklyCreditPace"]["burnRateRecentCreditsPerHour"] > 0

    # Same database, same instant: lift the cap so every in-cutoff row is
    # hydrated, and compare against the capped response.
    monkeypatch.setattr(dashboard_service, "_PROJECTION_EWMA_TAIL_ROWS", 10**6)
    await prepare_read_snapshot("/api/dashboard/projections")
    uncapped = await async_client.get("/api/dashboard/projections")
    assert uncapped.status_code == 200
    uncapped_payload = uncapped.json()

    # One primary-window fetch per request (weekly-only primary-source
    # account, no secondary rows). The capped fetch hydrates the 18 rows
    # inside the 3h floor plus the 64-row tail across both PostgreSQL and SQLite.
    assert len(fetched_row_counts) == 2
    capped_rows, uncapped_rows = fetched_row_counts
    assert uncapped_rows == 7 * 24 * 6
    assert capped_rows == 18 + 64

    _assert_json_close(
        capped_payload["depletionSecondary"], uncapped_payload["depletionSecondary"], "$.depletionSecondary"
    )
    _assert_json_close(capped_payload["weeklyCreditPace"], uncapped_payload["weeklyCreditPace"], "$.weeklyCreditPace")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("timeframe", "expected_requests", "expected_bucket_count"),
    [
        ("1d", 1, 24),
        ("30d", 2, 30),
    ],
)
async def test_dashboard_overview_respects_selected_timeframe(
    async_client,
    db_setup,
    timeframe: str,
    expected_requests: int,
    expected_bucket_count: int,
):
    now = utcnow().replace(microsecond=0)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)
        logs_repo = RequestLogsRepository(session)

        await accounts_repo.upsert(_make_account("acc_timeframe", "timeframe@example.com"))
        await usage_repo.add_entry(
            "acc_timeframe",
            20.0,
            window="primary",
            recorded_at=now - timedelta(minutes=5),
        )
        await usage_repo.add_entry(
            "acc_timeframe",
            40.0,
            window="secondary",
            recorded_at=now - timedelta(minutes=2),
        )
        await logs_repo.add_log(
            account_id="acc_timeframe",
            request_id="req_recent",
            model="gpt-5.1",
            input_tokens=100,
            output_tokens=50,
            latency_ms=50,
            status="success",
            error_code=None,
            conversation_id="conv-timeframe-recent",
            requested_at=now - timedelta(hours=3),
        )
        await logs_repo.add_log(
            account_id="acc_timeframe",
            request_id="req_old",
            model="gpt-5.1",
            input_tokens=200,
            output_tokens=100,
            latency_ms=50,
            status="error",
            error_code="rate_limit_exceeded",
            conversation_id="conv-timeframe-old",
            requested_at=now - timedelta(days=2),
        )

    await prepare_read_snapshot(f"/api/dashboard/overview?timeframe={timeframe}")
    response = await async_client.get(f"/api/dashboard/overview?timeframe={timeframe}")
    assert response.status_code == 200
    payload = response.json()

    assert payload["timeframe"]["key"] == timeframe
    assert payload["timeframe"]["bucketCount"] == expected_bucket_count
    assert all(len(series) == expected_bucket_count for series in payload["trends"].values())
    assert any(point["v"] > 0 for point in payload["trends"]["conversations"])
    assert payload["summary"]["metrics"]["requests"] == expected_requests
    assert payload["summary"]["metrics"]["conversations"] == expected_requests
    if timeframe == "1d":
        assert payload["summary"]["metrics"]["errorCount"] == 0
        assert payload["summary"]["metrics"]["topError"] is None
    else:
        assert payload["summary"]["metrics"]["errorCount"] == 1
        assert payload["summary"]["metrics"]["topError"] == "rate_limit_exceeded"


@pytest.mark.asyncio
async def test_dashboard_overview_error_rate_excludes_cancelled_requests(async_client, db_setup):
    """Regression for #1552: cancelled/client_disconnected terminals are
    normal agent lifecycle — they must not inflate the overview error rate
    or top error, and they surface as a distinct cancelled count."""
    now = utcnow().replace(microsecond=0)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)
        logs_repo = RequestLogsRepository(session)

        await accounts_repo.upsert(_make_account("acc_cancelled", "cancelled@example.com"))
        await usage_repo.add_entry(
            "acc_cancelled",
            20.0,
            window="primary",
            recorded_at=now - timedelta(minutes=5),
        )
        await usage_repo.add_entry(
            "acc_cancelled",
            40.0,
            window="secondary",
            recorded_at=now - timedelta(minutes=2),
        )
        await logs_repo.add_log(
            account_id="acc_cancelled",
            request_id="req_cx_success",
            model="gpt-5.1",
            input_tokens=100,
            output_tokens=50,
            latency_ms=50,
            status="success",
            error_code=None,
            requested_at=now - timedelta(minutes=10),
        )
        # Cancelled rows dominate the window (multi-agent disconnect churn).
        for index in range(2):
            await logs_repo.add_log(
                account_id="acc_cancelled",
                request_id=f"req_cx_cancelled_{index}",
                model="gpt-5.1",
                input_tokens=10,
                output_tokens=0,
                latency_ms=20,
                status="cancelled",
                error_code="client_disconnected",
                requested_at=now - timedelta(minutes=20 + index),
            )
        await logs_repo.add_log(
            account_id="acc_cancelled",
            request_id="req_cx_error",
            model="gpt-5.1",
            input_tokens=10,
            output_tokens=0,
            latency_ms=20,
            status="error",
            error_code="upstream_500",
            requested_at=now - timedelta(minutes=30),
        )

    await prepare_read_snapshot("/api/dashboard/overview")
    response = await async_client.get("/api/dashboard/overview")
    assert response.status_code == 200
    metrics = response.json()["summary"]["metrics"]

    assert metrics["requests"] == 4
    assert metrics["errorCount"] == 1
    assert metrics["errorRate"] == pytest.approx(0.25)
    assert metrics["cancelledCount"] == 2
    assert metrics["topError"] == "upstream_500"


@pytest.mark.asyncio
async def test_dashboard_overview_invalid_timeframe_returns_validation_error(async_client):
    await prepare_read_snapshot("/api/dashboard/overview?timeframe=90d")
    response = await async_client.get("/api/dashboard/overview?timeframe=90d")
    assert response.status_code == 422

    payload = response.json()
    assert payload["error"]["code"] == "validation_error"


@pytest.mark.asyncio
async def test_dashboard_overview_summary_uses_exact_timeframe_even_when_trends_skip_partial_leading_bucket(
    async_client,
    db_setup,
    monkeypatch: pytest.MonkeyPatch,
):
    fixed_now = datetime(2026, 4, 3, 10, 37, 0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: fixed_now)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)
        logs_repo = RequestLogsRepository(session)

        await accounts_repo.upsert(_make_account("acc_partial", "partial@example.com"))
        await usage_repo.add_entry(
            "acc_partial",
            20.0,
            window="primary",
            recorded_at=fixed_now - timedelta(minutes=5),
        )
        await usage_repo.add_entry(
            "acc_partial",
            40.0,
            window="secondary",
            recorded_at=fixed_now - timedelta(minutes=2),
        )
        await logs_repo.add_log(
            account_id="acc_partial",
            request_id="req_partial_error",
            model="gpt-5.1",
            input_tokens=100,
            output_tokens=50,
            latency_ms=50,
            status="error",
            error_code="rate_limit_exceeded",
            requested_at=fixed_now - timedelta(hours=23, minutes=52),
        )

    await prepare_read_snapshot("/api/dashboard/overview?timeframe=1d")
    response = await async_client.get("/api/dashboard/overview?timeframe=1d")
    assert response.status_code == 200

    payload = response.json()
    assert payload["summary"]["metrics"]["requests"] == 1
    assert payload["summary"]["metrics"]["tokens"] == 150
    assert payload["summary"]["metrics"]["errorCount"] == 1
    assert payload["summary"]["metrics"]["topError"] == "rate_limit_exceeded"
    assert all(point["v"] == 0 for point in payload["trends"]["requests"])


@pytest.mark.asyncio
async def test_dashboard_overview_includes_previous_window_summary_when_history_covers_full_cycle(
    async_client,
    db_setup,
    monkeypatch: pytest.MonkeyPatch,
):
    fixed_now = datetime(2026, 4, 3, 10, 37, 0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: fixed_now)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)
        logs_repo = RequestLogsRepository(session)

        await accounts_repo.upsert(_make_account("acc_compare", "compare@example.com"))
        await usage_repo.add_entry(
            "acc_compare",
            20.0,
            window="primary",
            recorded_at=fixed_now - timedelta(minutes=5),
        )
        await usage_repo.add_entry(
            "acc_compare",
            40.0,
            window="secondary",
            recorded_at=fixed_now - timedelta(minutes=2),
        )
        await logs_repo.add_log(
            account_id="acc_compare",
            request_id="req_compare_coverage",
            model="gpt-5.1",
            input_tokens=1,
            output_tokens=0,
            latency_ms=50,
            status="success",
            error_code=None,
            requested_at=fixed_now - timedelta(days=2, minutes=1),
        )
        await logs_repo.add_log(
            account_id="acc_compare",
            request_id="req_compare_previous",
            model="gpt-5.1",
            input_tokens=200,
            output_tokens=100,
            latency_ms=50,
            status="success",
            error_code=None,
            requested_at=fixed_now - timedelta(days=1, hours=1),
        )
        await logs_repo.add_log(
            account_id="acc_compare",
            request_id="req_compare_current",
            model="gpt-5.1",
            input_tokens=100,
            output_tokens=50,
            latency_ms=50,
            status="success",
            error_code=None,
            requested_at=fixed_now - timedelta(hours=2),
        )

    await prepare_read_snapshot("/api/dashboard/overview?timeframe=1d")
    response = await async_client.get("/api/dashboard/overview?timeframe=1d")
    assert response.status_code == 200

    payload = response.json()
    assert payload["summary"]["metrics"]["requests"] == 1
    assert payload["summary"]["metrics"]["tokens"] == 150
    assert payload["summary"]["comparison"] == {
        "canCompare": True,
        "previous": {
            "requests": 1,
            "tokens": 300,
            "costUsd": pytest.approx(0.00125),
        },
    }


@pytest.mark.asyncio
async def test_dashboard_overview_hides_previous_window_summary_when_history_does_not_cover_full_cycle(
    async_client,
    db_setup,
    monkeypatch: pytest.MonkeyPatch,
):
    fixed_now = datetime(2026, 4, 3, 10, 37, 0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: fixed_now)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)
        logs_repo = RequestLogsRepository(session)

        await accounts_repo.upsert(_make_account("acc_partial_compare", "partial-compare@example.com"))
        await usage_repo.add_entry(
            "acc_partial_compare",
            20.0,
            window="primary",
            recorded_at=fixed_now - timedelta(minutes=5),
        )
        await usage_repo.add_entry(
            "acc_partial_compare",
            40.0,
            window="secondary",
            recorded_at=fixed_now - timedelta(minutes=2),
        )
        await logs_repo.add_log(
            account_id="acc_partial_compare",
            request_id="req_partial_previous",
            model="gpt-5.1",
            input_tokens=200,
            output_tokens=100,
            latency_ms=50,
            status="success",
            error_code=None,
            requested_at=fixed_now - timedelta(days=1, hours=1),
        )
        await logs_repo.add_log(
            account_id="acc_partial_compare",
            request_id="req_partial_current",
            model="gpt-5.1",
            input_tokens=100,
            output_tokens=50,
            latency_ms=50,
            status="success",
            error_code=None,
            requested_at=fixed_now - timedelta(hours=2),
        )

    await prepare_read_snapshot("/api/dashboard/overview?timeframe=1d")
    response = await async_client.get("/api/dashboard/overview?timeframe=1d")
    assert response.status_code == 200

    payload = response.json()
    assert payload["summary"]["comparison"]["canCompare"] is False


@pytest.mark.asyncio
async def test_dashboard_overview_exposes_zero_previous_window_totals_when_full_cycle_has_no_usage(
    async_client,
    db_setup,
    monkeypatch: pytest.MonkeyPatch,
):
    fixed_now = datetime(2026, 4, 3, 10, 37, 0)
    monkeypatch.setattr("app.modules.dashboard.service.utcnow", lambda: fixed_now)

    async with SessionLocal() as session:
        accounts_repo = AccountsRepository(session)
        usage_repo = UsageRepository(session)
        logs_repo = RequestLogsRepository(session)

        await accounts_repo.upsert(_make_account("acc_zero_compare", "zero-compare@example.com"))
        await usage_repo.add_entry(
            "acc_zero_compare",
            20.0,
            window="primary",
            recorded_at=fixed_now - timedelta(minutes=5),
        )
        await usage_repo.add_entry(
            "acc_zero_compare",
            40.0,
            window="secondary",
            recorded_at=fixed_now - timedelta(minutes=2),
        )
        await logs_repo.add_log(
            account_id="acc_zero_compare",
            request_id="req_zero_coverage",
            model="gpt-5.1",
            input_tokens=1,
            output_tokens=0,
            latency_ms=50,
            status="success",
            error_code=None,
            requested_at=fixed_now - timedelta(days=2, minutes=1),
        )
        await logs_repo.add_log(
            account_id="acc_zero_compare",
            request_id="req_zero_current",
            model="gpt-5.1",
            input_tokens=100,
            output_tokens=50,
            latency_ms=50,
            status="success",
            error_code=None,
            requested_at=fixed_now - timedelta(hours=2),
        )

    await prepare_read_snapshot("/api/dashboard/overview?timeframe=1d")
    response = await async_client.get("/api/dashboard/overview?timeframe=1d")
    assert response.status_code == 200

    payload = response.json()
    assert payload["summary"]["comparison"] == {
        "canCompare": True,
        "previous": {
            "requests": 0,
            "tokens": 0,
            "costUsd": 0.0,
        },
    }
