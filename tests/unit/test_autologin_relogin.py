from __future__ import annotations

import asyncio
import json
import logging
from typing import cast

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.db.models import AccountStatus
from app.modules.autologin.local.client import LocalAutologinClient
from app.modules.autologin.local.store import LocalAutologinStore
from app.modules.autologin.local.supervisor import LocalAutologinSupervisor
from app.modules.autologin.relogin import (
    AutologinRecordSnapshot,
    AutoReloginScheduler,
    MetisAccountView,
    auto_relogin_coverage,
    plan_auto_relogin,
)

pytestmark = pytest.mark.unit

_SECRET = "JBSWY3DPEHPK3PXP"
_PASSWORD = "test-password-not-a-real-credential"
_NOW = 10_000.0


@pytest.fixture
def store(tmp_path):
    return LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))


class NoAttemptStore(LocalAutologinStore):
    """Test guard: the scheduler core must never drive an attempt itself."""

    def claim_attempt(self, *args, **kwargs):
        raise AssertionError("scheduler attempted to claim a sign-in attempt")

    def heartbeat_attempt(self, *args, **kwargs):
        raise AssertionError("scheduler attempted to heartbeat a sign-in attempt")

    def finish_attempt(self, *args, **kwargs):
        raise AssertionError("scheduler attempted to finish a sign-in attempt")


def _view(
    email: str,
    account_id: str,
    status: AccountStatus = AccountStatus.REAUTH_REQUIRED,
    *,
    chatgpt_account_id: str | None = None,
    workspace_id: str | None = None,
) -> MetisAccountView:
    return MetisAccountView(
        account_id=account_id,
        email=email,
        status=status,
        chatgpt_account_id=chatgpt_account_id,
        workspace_id=workspace_id,
    )


def _loader(views: list[MetisAccountView]):
    async def load() -> list[MetisAccountView]:
        return list(views)

    return load


def _record(
    store: LocalAutologinStore,
    email: str,
    *,
    account_id: str | None = None,
    complete: bool = True,
    **state,
) -> int:
    n = store.create_account(email)
    store.set_account_email(n, email)
    if complete:
        store.save_credentials(n, email=email, password=_PASSWORD, totp_secret=_SECRET)
    else:
        store.save_credentials(n, email=email, password=_PASSWORD)
    if account_id is not None:
        store.mark_onboarding(n, "done", account_id=account_id)
    if state:
        store.save_state(n, **state)
    return n


def _scheduler(store: LocalAutologinStore, views: list[MetisAccountView], **kwargs) -> AutoReloginScheduler:
    return AutoReloginScheduler(store, accounts_loader=_loader(views), clock=lambda: _NOW, **kwargs)


async def test_reauth_required_account_is_enqueued_via_onboarding_marker(store) -> None:
    n = _record(store, "seat@example.org", account_id="acc-1")

    report = await _scheduler(store, [_view("seat@example.org", "acc-1")]).tick()

    assert report.enqueued_records == (n,)
    assert report.skipped == {}
    assert store.queue_items() == [{"n": n, "added": _NOW}]


async def test_email_fallback_maps_account_without_onboarding_marker(store) -> None:
    n = _record(store, "seat@example.org")

    report = await _scheduler(store, [_view("seat@example.org", "acc-1")]).tick()

    assert report.enqueued_records == (n,)
    assert report.skipped == {}


async def test_exact_identity_duplicate_uses_the_record_owned_by_active_row(store) -> None:
    n = _record(store, "seat@example.org", account_id="acc-active")
    views = [
        _view(
            "seat@example.org",
            "acc-active",
            AccountStatus.ACTIVE,
            chatgpt_account_id="upstream-1",
        ),
        _view(
            "SEAT@example.org",
            "acc-reauth",
            chatgpt_account_id="upstream-1",
        ),
    ]

    report = await _scheduler(store, views).tick()

    assert report.enqueued_records == (n,)
    assert report.skipped == {"not_reauth_required": 1}


async def test_owned_record_does_not_follow_email_to_another_upstream_identity(store) -> None:
    _record(store, "seat@example.org", account_id="acc-active")
    views = [
        _view(
            "seat@example.org",
            "acc-active",
            AccountStatus.ACTIVE,
            chatgpt_account_id="upstream-1",
        ),
        _view(
            "seat@example.org",
            "acc-reauth",
            chatgpt_account_id="upstream-2",
        ),
    ]

    report = await _scheduler(store, views).tick()

    assert report.enqueued_records == ()
    assert report.skipped == {"not_reauth_required": 1, "no_autologin_record": 1}


async def test_codex_scheduler_never_uses_a_grok_record_with_the_same_email(store) -> None:
    email = "shared@example.org"
    grok = store.create_account(email, provider="grok")
    store.set_account_email(grok, email)
    store.save_credentials(grok, email=email, password=_PASSWORD)
    scheduler = _scheduler(store, [_view(email, "codex-1")])
    assert (await scheduler.tick()).enqueued_records == ()
    assert store.queue_items() == []
    codex = _record(store, email)
    assert (await scheduler.tick()).enqueued_records == (codex,)
    assert store.queue_position(grok) is None


async def test_legacy_codex_scheduler_skips_inactive_provider_before_reading_private_files(store) -> None:
    old = _record(store, "legacy@example.org")
    foreign = _record(store, "other@example.org", account_id="codex-1")
    registry = store.root / "registry.json"
    data = json.loads(registry.read_text())
    del data["accounts"][str(old)]["provider"]
    data["accounts"][str(foreign)]["provider"] = "gemini"
    registry.write_text(json.dumps(data))
    (store.root / "credentials" / f"acc{foreign}.enc").write_bytes(b"not-readable-by-this-build")
    report = await _scheduler(store, [_view("legacy@example.org", "codex-1")]).tick()
    assert report.enqueued_records == (old,)
    assert store.queue_items() == [{"n": old, "added": _NOW}]


async def test_missing_identity_is_skipped(store) -> None:
    _record(store, "other@example.org", account_id="acc-1")

    report = await _scheduler(store, [_view("unknown@example.org", "acc-2")]).tick()

    assert report.enqueued_records == ()
    assert report.skipped == {"no_autologin_record": 1}
    assert store.queue_items() == []


async def test_record_owned_by_another_account_is_not_matched_by_email(store) -> None:
    _record(store, "seat@example.org", account_id="acc-1")

    report = await _scheduler(store, [_view("seat@example.org", "acc-2")]).tick()

    assert report.enqueued_records == ()
    assert report.skipped == {"no_autologin_record": 1}
    assert store.queue_items() == []


async def test_ambiguous_email_match_is_skipped(store) -> None:
    _record(store, "seat@example.org")
    duplicate = _record(store, "seat@example.org")

    report = await _scheduler(store, [_view("seat@example.org", "acc-1")]).tick()

    assert report.enqueued_records == ()
    assert report.skipped == {"ambiguous_identity": 1}
    assert store.queue_position(duplicate) is None


async def test_ambiguous_onboarding_ownership_is_skipped(store) -> None:
    _record(store, "first@example.org", account_id="acc-1")
    _record(store, "second@example.org", account_id="acc-1")

    report = await _scheduler(store, [_view("second@example.org", "acc-1")]).tick()

    assert report.enqueued_records == ()
    assert report.skipped == {"ambiguous_identity": 1}


async def test_non_reauth_statuses_are_never_enqueued(store) -> None:
    n = _record(store, "seat@example.org", account_id="acc-1")
    views = [
        _view("seat@example.org", "acc-1", status)
        for status in (
            AccountStatus.ACTIVE,
            AccountStatus.RATE_LIMITED,
            AccountStatus.QUOTA_EXCEEDED,
            AccountStatus.PAUSED,
            AccountStatus.DEACTIVATED,
        )
    ]

    report = await _scheduler(store, views).tick()

    assert report.enqueued_records == ()
    assert report.skipped == {"not_reauth_required": 5}
    assert store.queue_position(n) is None


async def test_duplicate_suppression_keeps_single_queue_entry(store) -> None:
    n = _record(store, "seat@example.org", account_id="acc-1")
    scheduler = _scheduler(store, [_view("seat@example.org", "acc-1")])

    first = await scheduler.tick()
    second = await scheduler.tick()

    assert first.enqueued_records == (n,)
    assert second.enqueued_records == ()
    assert second.skipped == {"already_queued": 1}
    assert store.queue_items() == [{"n": n, "added": _NOW}]


async def test_active_attempt_suppresses_enqueue(store) -> None:
    n = _record(store, "seat@example.org", account_id="acc-1", state="running", attempt_id="attempt", last_attempt=_NOW)

    report = await _scheduler(store, [_view("seat@example.org", "acc-1")]).tick()

    assert report.enqueued_records == ()
    assert report.skipped == {"active_attempt": 1}
    assert store.queue_position(n) is None


async def test_cooldown_gate_and_expiry(store) -> None:
    n = _record(store, "seat@example.org", account_id="acc-1", last_attempt=_NOW - 1000)

    cooling = await _scheduler(store, [_view("seat@example.org", "acc-1")]).tick()
    assert cooling.enqueued_records == ()
    assert cooling.skipped == {"cooldown": 1}

    expired = await AutoReloginScheduler(
        store,
        accounts_loader=_loader([_view("seat@example.org", "acc-1")]),
        clock=lambda: _NOW + 1800,
    ).tick()
    assert expired.enqueued_records == (n,)
    assert expired.skipped == {}


async def test_unreadable_record_cannot_abort_a_relogin_tick(store, caplog) -> None:
    broken = _record(store, "broken@example.org", account_id="broken")
    healthy = _record(store, "ready@example.org", account_id="ready")
    (store.root / "credentials" / f"acc{broken}.enc").write_bytes(b"corrupt-test-fixture")
    views = [_view("broken@example.org", "broken"), _view("ready@example.org", "ready")]
    result = await _scheduler(store, views).tick()
    assert result.enqueued_records == (healthy,)
    assert result.skipped == {"credentials_incomplete": 1}
    assert "corrupt-test-fixture" not in repr(result) + caplog.text
    assert "broken@example.org" not in repr(result) + caplog.text


async def test_halt_and_failure_budget_gate(store) -> None:
    halted = _record(store, "halted@example.org", account_id="acc-1", halt=True)
    exhausted = _record(store, "exhausted@example.org", account_id="acc-2", failures=3)
    retryable = _record(store, "retryable@example.org", account_id="acc-3", failures=2)

    report = await _scheduler(
        store,
        [
            _view("halted@example.org", "acc-1"),
            _view("exhausted@example.org", "acc-2"),
            _view("retryable@example.org", "acc-3"),
        ],
    ).tick()

    assert report.enqueued_records == (retryable,)
    assert report.skipped == {"halted": 2}
    assert store.queue_position(halted) is None
    assert store.queue_position(exhausted) is None


@pytest.mark.parametrize("queued", [True, False])
async def test_legacy_parked_record_requires_operator_after_cooldown(store, queued) -> None:
    n = _record(store, "seat@example.org", account_id="seat", state="parked", step="owner_wait", halt=False)
    if queued:
        store.enqueue(n, now=_NOW - 3600)
    accounts = [_view("seat@example.org", "seat")]
    result = await _scheduler(store, accounts).tick()
    assert not result.enqueued_records
    coverage = auto_relogin_coverage(accounts, store=store, now=_NOW)
    assert (coverage.ready, coverage.pending, coverage.stopped) == (0, 0, 1)


@pytest.mark.parametrize("state", ["failed", "need_help", "waiting_owner"])
async def test_old_email_challenge_stays_manual_without_halt(store, state, monkeypatch) -> None:
    with monkeypatch.context() as clock:
        clock.setattr("app.modules.autologin.local.store.time.time", lambda: _NOW - 3600)
        n = _record(store, "seat@example.org", account_id="seat", state=state, step="email_code", halt=False)
    accounts = [_view("seat@example.org", "seat")]
    result = await _scheduler(store, accounts).tick()
    assert result.skipped == {"halted": 1}
    assert not result.enqueued_records and not store.queue_items()
    coverage = auto_relogin_coverage(accounts, store=store, now=_NOW)
    assert (coverage.email_code, coverage.stopped, coverage.ready) == (1, 1, 0)
    client = LocalAutologinClient(store)
    rows = (await client.request("GET", "/accounts"))["accounts"]
    client.attach_pool_recovery(rows, accounts)
    [row] = rows
    assert row["n"] == n and row["auto"]["halt"] and not row["auto"]["window"]
    assert row["email_recovery_account_id"] == "seat"


async def test_incomplete_credentials_gate(store) -> None:
    _record(store, "seat@example.org", account_id="acc-1", complete=False)

    report = await _scheduler(store, [_view("seat@example.org", "acc-1")]).tick()

    assert report.enqueued_records == ()
    assert report.skipped == {"credentials_incomplete": 1}


async def test_tick_respects_scan_and_enqueue_bounds(store) -> None:
    _record(store, "a@example.org", account_id="acc-1")
    _record(store, "b@example.org", account_id="acc-2")
    views = [_view("a@example.org", "acc-1"), _view("b@example.org", "acc-2")]

    scan_bounded = await _scheduler(store, views, max_scan_per_tick=1).tick()
    assert scan_bounded.scan_truncated is True
    assert scan_bounded.scanned_accounts == 2
    assert scan_bounded.skipped["scan_budget"] == 1
    assert len(scan_bounded.enqueued_records) == 1

    store.remove_from_queue(scan_bounded.enqueued_records[0])
    enqueue_bounded = await _scheduler(store, views, max_enqueue_per_tick=1).tick()
    assert enqueue_bounded.scan_truncated is False
    assert len(enqueue_bounded.enqueued_records) == 1
    assert enqueue_bounded.skipped["enqueue_budget"] == 1
    assert store.queue_position(enqueue_bounded.enqueued_records[0]) == (1, 1)


async def test_later_tick_reaches_eligible_account_beyond_scan_prefix(store) -> None:
    n = _record(store, "b@example.org", account_id="acc-2")
    scheduler = _scheduler(
        store,
        [_view("a@example.org", "acc-1"), _view("b@example.org", "acc-2")],
        max_scan_per_tick=1,
    )

    first = await scheduler.tick()
    second = await scheduler.tick()

    assert first.enqueued_records == ()
    assert first.scan_truncated is True
    assert second.enqueued_records == (n,)
    assert second.scan_truncated is True
    assert store.queue_position(n) == (1, 1)


def test_coverage_groups_accounts_by_operator_action(store) -> None:
    _record(store, "ready@example.org", account_id="ready")
    _record(store, "cooling@example.org", account_id="cooling", last_attempt=_NOW - 60)
    _record(store, "halted@example.org", account_id="halted", halt=True)
    _record(store, "incomplete@example.org", account_id="incomplete", complete=False)
    _record(store, "other@example.org", account_id="other")

    coverage = auto_relogin_coverage(
        [
            _view("ready@example.org", "ready"),
            _view("cooling@example.org", "cooling"),
            _view("halted@example.org", "halted"),
            _view("incomplete@example.org", "incomplete"),
            _view("missing@example.org", "missing"),
            _view("ready@example.org", "active", AccountStatus.ACTIVE),
        ],
        store=store,
        now=_NOW,
    )

    assert coverage.ready == 1
    assert coverage.pending == 1
    assert coverage.stopped == 1
    assert coverage.missing_credentials == 2
    assert coverage.attention == 1
    assert coverage.needs_action == 0
    assert coverage.errors == 1


def test_coverage_separates_current_email_waits_from_old_and_unrelated_alerts(store) -> None:
    accounts = [
        _view("one@example.org", "one"),
        _view("two@example.org", "two"),
        _view("three@example.org", "three"),
        _view("four@example.org", "four"),
        _view("five@example.org", "five"),
        _view("six@example.org", "six"),
        _view("working@example.org", "working", AccountStatus.ACTIVE),
        _view("limit@example.org", "limit", AccountStatus.RATE_LIMITED),
    ]
    _record(store, "ONE@example.org", state="parked", step="email_code", halt=True)
    _record(store, "two@example.org", account_id="two", state="need_help", step="email_code")
    _record(store, "three@example.org", state="failed", step="account_blocked", halt=True)
    _record(store, "four@example.org", last_attempt=_NOW - 30)
    store.enqueue(_record(store, "five@example.org"), now=_NOW)
    _record(store, "working@example.org", account_id="working", state="parked", step="email_code")
    _record(store, "limit@example.org", account_id="limit", state="failed", step="browser")
    _record(store, "unmatched@example.org", state="parked", step="email_code")
    grok = store.create_account("grok@example.org", provider="grok")
    store.save_state(grok, state="failed")

    coverage = auto_relogin_coverage(accounts, store=store, now=_NOW)
    assert (coverage.ready, coverage.pending, coverage.stopped, coverage.missing_credentials) == (0, 3, 2, 1)
    assert (coverage.running, coverage.queued, coverage.cooldown) == (1, 1, 1)
    assert (coverage.email_code, coverage.blocked) == (2, 1)
    assert (coverage.attention, coverage.needs_action, coverage.errors) == (6, 3, 3)
    assert (coverage.attention_reauth, coverage.attention_active, coverage.attention_limited) == (2, 1, 1)


def test_coverage_reads_one_registry_per_measurement(store, monkeypatch) -> None:
    from collections import Counter

    views = [_view(f"record-{i}@example.org", f"acc-{i}") for i in range(24)]
    for i, view in enumerate(views):
        _record(store, view.email, account_id=view.account_id, complete=False, halt=i == 0)
    (store.root / "credentials" / "acc2.enc").write_bytes(b"corrupt-test-fixture")
    n = store.create_account("other", provider="grok")
    store.save_state(n, state="parked")
    store.enqueue(n, now=_NOW)
    raw_read = store._read_json
    reads = Counter()

    def counted(path):
        reads[path.name] += 1
        return raw_read(path)

    monkeypatch.setattr(store, "_read_json", counted)
    first = auto_relogin_coverage(views, store=store, now=_NOW)
    assert (first.stopped, first.missing_credentials, first.needs_action) == (1, 23, 1)
    assert reads["registry.json"] == reads["queue.json"] == 1
    store.save_state(1, halt=False)
    second = auto_relogin_coverage(views, store=store, now=_NOW)
    assert (second.stopped, second.missing_credentials, second.needs_action) == (0, 24, 1)
    assert reads["registry.json"] == reads["queue.json"] == 2
    assert [row["n"] for row in store.queue_items()] == [n]


def test_coverage_matches_console_attention_categories(store) -> None:
    for index in range(50):
        _record(store, f"parked-{index}@example.org", state="parked")
    for index in range(16):
        _record(store, f"failed-{index}@example.org", state="failed", error="fixture")
    _record(store, "running@example.org", state="running")
    _record(store, "done@example.org", state="done")
    _record(store, "idle@example.org")
    grok = store.create_account("grok@example.org", provider="grok")
    store.set_account_email(grok, "grok@example.org")
    store.save_state(grok, state="parked")

    coverage = auto_relogin_coverage([], store=store, now=_NOW)

    assert coverage.needs_action == 51
    assert coverage.errors == 16
    assert coverage.attention == 67


async def test_scheduler_never_claims_or_drives_attempts(tmp_path) -> None:
    store = NoAttemptStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    _record(store, "seat@example.org", account_id="acc-1")

    scheduler = AutoReloginScheduler(
        cast(LocalAutologinStore, store),
        accounts_loader=_loader([_view("seat@example.org", "acc-1")]),
        clock=lambda: _NOW,
    )
    report = await scheduler.tick()

    assert report.enqueued_records == (store.queue_items()[0]["n"],)


async def test_tick_report_and_logs_stay_free_of_secrets(store, caplog) -> None:
    _record(store, "seat@example.org", account_id="acc-1")

    with caplog.at_level(logging.INFO):
        report = await _scheduler(store, [_view("seat@example.org", "acc-1")]).tick()

    rendered = f"{report!r} {caplog.text}"
    assert "seat@example.org" not in rendered
    assert _PASSWORD not in rendered
    assert _SECRET not in rendered


def test_plan_skips_ineligible_records_without_store_access() -> None:
    records = [
        AutologinRecordSnapshot(
            n=1,
            email="queued@example.org",
            onboarding_account_id="acc-1",
            credentials_complete=True,
            halt=False,
            failures=0,
            last_attempt=0.0,
            in_queue=True,
            active=False,
        ),
        AutologinRecordSnapshot(
            n=2,
            email="halted@example.org",
            onboarding_account_id="acc-2",
            credentials_complete=True,
            halt=True,
            failures=0,
            last_attempt=0.0,
            in_queue=False,
            active=False,
        ),
        AutologinRecordSnapshot(
            n=3,
            email="cooling@example.org",
            onboarding_account_id="acc-3",
            credentials_complete=True,
            halt=False,
            failures=1,
            last_attempt=_NOW - 60,
            in_queue=False,
            active=False,
        ),
        AutologinRecordSnapshot(
            n=4,
            email="ready@example.org",
            onboarding_account_id="acc-4",
            credentials_complete=True,
            halt=False,
            failures=0,
            last_attempt=0.0,
            in_queue=False,
            active=False,
        ),
    ]
    accounts = [
        _view("queued@example.org", "acc-1"),
        _view("halted@example.org", "acc-2"),
        _view("cooling@example.org", "acc-3"),
        _view("ready@example.org", "acc-4"),
    ]

    plan, skipped = plan_auto_relogin(accounts, records, now=_NOW)

    assert plan == [("acc-4", 4)]
    assert skipped == {"already_queued": 1, "halted": 1, "cooldown": 1}


class _DrainBrowser:
    async def screen(self, width: int) -> dict[str, object]:
        return {"w": width}

    async def click(self, x: int, y: int) -> None:
        return None

    async def reload(self) -> None:
        return None

    async def back(self) -> None:
        return None

    async def wait(self) -> None:
        await asyncio.Event().wait()

    async def close(self) -> None:
        return None


class _DrainFactory:
    def __init__(self) -> None:
        self.browser = _DrainBrowser()

    async def start(self, n: int, attempt_id: str, profile_dir, *, allowed_hosts=None) -> _DrainBrowser:
        return self.browser


class _DoneWorker:
    def __init__(self, store: LocalAutologinStore, n: int, attempt_id: str) -> None:
        self.store = store
        self.n = n
        self.attempt_id = attempt_id

    async def run(self) -> None:
        self.store.finish_attempt(self.n, self.attempt_id, status="done")


async def test_scheduler_tick_feeds_supervisor_queue_drain(tmp_path) -> None:
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = _record(store, "seat@example.org", account_id="acc-1")
    scheduler = _scheduler(store, [_view("seat@example.org", "acc-1")])
    supervisor = LocalAutologinSupervisor(
        store,
        _DrainFactory(),
        worker_factory=lambda n, attempt_id, browser: _DoneWorker(store, n, attempt_id),
    )
    try:
        enqueued = await scheduler.tick()
        assert enqueued.enqueued_records == (n,)

        drained = await supervisor.drain_queue()

        assert drained.claimed_n == n
        assert drained.attempt_started is True
        assert store.queue_items() == []
        for _ in range(100):
            if store.load_state(n).get("state") == "done":
                break
            await asyncio.sleep(0.01)
        assert store.load_state(n)["state"] == "done"
        assert store.current_attempt() is None
    finally:
        await supervisor.close()


async def test_primary_pending_record_is_not_enqueued_automatically(store) -> None:
    n = _record(store, "pending@example.org")
    store.request_onboarding(n)
    store.save_state(n, last_attempt=_NOW - 1801)

    report = await _scheduler(store, []).tick()

    assert report.enqueued_records == ()
    assert store.queue_position(n) is None


async def test_pending_records_do_not_change_existing_queue(store) -> None:
    queued = _record(store, "queued@example.org")
    store.request_onboarding(queued)
    store.enqueue(queued)
    cooling = _record(store, "cooling@example.org")
    store.request_onboarding(cooling)
    store.save_state(cooling, last_attempt=_NOW - 100)
    halted = _record(store, "halted@example.org")
    store.request_onboarding(halted)
    store.save_state(halted, halt=True)
    exhausted = _record(store, "exhausted@example.org")
    store.request_onboarding(exhausted)
    store.save_state(exhausted, failures=3)
    incomplete = _record(store, "incomplete@example.org", complete=False)
    store.request_onboarding(incomplete)

    report = await _scheduler(store, []).tick()

    assert report.enqueued_records == ()
    assert [item["n"] for item in store.queue_items()] == [queued]
