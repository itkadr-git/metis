from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.accounts.service import AccountsService
from app.modules.autologin.local.client import LocalAutologinClient
from app.modules.autologin.local.driver import AttemptFailed, AttemptParked
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore
from app.modules.autologin.local.supervisor import (
    _DRAIN_MAX_EXAMINED,
    LocalAutologinSupervisor,
)
from app.modules.autologin.service import AutologinUpstreamError

pytestmark = pytest.mark.unit


class FakeBrowser:
    def __init__(self) -> None:
        self.closed = False
        self.clicks: list[tuple[int, int]] = []
        self.reloads = 0
        self.backs = 0
        self._closed = asyncio.Event()

    async def screen(self, width: int):
        return {
            "jpeg_b64": "ZmFrZQ==",
            "w": width,
            "screen_w": 1280,
            "screen_h": 800,
            "state": "running",
            "step": "browser",
            "url_host": "auth.openai.com",
            "ts": 1000.0,
        }

    async def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))

    async def reload(self) -> None:
        self.reloads += 1

    async def back(self) -> None:
        self.backs += 1

    async def wait(self) -> None:
        await self._closed.wait()

    async def close(self) -> None:
        self.closed = True
        self._closed.set()


class FakeFactory:
    def __init__(self, error: Exception | None = None) -> None:
        self.browser = FakeBrowser()
        self.error = error
        self.started = asyncio.Event()
        self.cleanup_stale = AsyncMock(return_value=True)

    async def start(self, n: int, attempt_id: str, profile_dir, *, allowed_hosts=None):
        self.started.set()
        if self.error is not None:
            raise self.error
        return self.browser


_PASSWORD = "test-password-not-a-real-credential"
_SECRET = "JBSWY3DPEHPK3PXP"


def _store(tmp_path):
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account("first@example.org")
    store.save_credentials(
        n,
        email="first@example.org",
        password=_PASSWORD,
        totp_secret=_SECRET,
    )
    return store, n


def _add_record(store, email, *, complete=True, **state) -> int:
    n = store.create_account(email)
    store.set_account_email(n, email)
    if complete:
        store.save_credentials(n, email=email, password=_PASSWORD, totp_secret=_SECRET)
    else:
        store.save_credentials(n, email=email, password=_PASSWORD)
    if state:
        store.save_state(n, **state)
    return n


class DoneWorker:
    """Attempt worker that settles its own attempt as done."""

    def __init__(self, store: LocalAutologinStore, n: int, attempt_id: str) -> None:
        self.store = store
        self.n = n
        self.attempt_id = attempt_id

    async def run(self) -> None:
        self.store.finish_attempt(self.n, self.attempt_id, status="done")


def _done_worker_factory(store: LocalAutologinStore):
    return lambda n, attempt_id, browser: DoneWorker(store, n, attempt_id)


def _queue_numbers(store: LocalAutologinStore) -> list[int]:
    return [int(item["n"]) for item in store.queue_items()]


async def _wait_for_state(store: LocalAutologinStore, n: int, state: str) -> None:
    for _ in range(100):
        if store.load_state(n).get("state") == state:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"attempt never reached state {state!r}")


@pytest.mark.asyncio
async def test_client_controls_current_browser_and_cancel(tmp_path) -> None:
    store, n = _store(tmp_path)
    factory = FakeFactory()
    supervisor = LocalAutologinSupervisor(store, factory)
    client = LocalAutologinClient(store, supervisor)
    try:
        started = await client.request("POST", f"/accounts/{n}/autologin")
        assert started["auto"]["state"] == "running"
        await asyncio.wait_for(factory.started.wait(), timeout=1)
        assert client._account_view(n)["auto"]["window"] is True

        screen = await client.request("GET", f"/accounts/{n}/screen", query={"w": 960})
        assert screen["w"] == 960
        await client.request(
            "POST",
            f"/accounts/{n}/input",
            payload={"input": {"kind": "click", "x": 213, "y": 336}},
        )
        await client.request("POST", f"/accounts/{n}/reload")
        await client.request("POST", f"/accounts/{n}/back")
        assert factory.browser.clicks == [(213, 336)]
        assert factory.browser.reloads == 1
        assert factory.browser.backs == 1

        with pytest.raises(AutologinUpstreamError) as error:
            await client.request(
                "POST",
                f"/accounts/{n}/input",
                payload={"input": {"kind": "click", "x": 1280, "y": 336}},
            )
        assert error.value.status == 400
        assert factory.browser.clicks == [(213, 336)]

        cancelled = await client.request("POST", f"/accounts/{n}/autologin/cancel")
        assert cancelled["auto"]["state"] == "failed"
        assert cancelled["auto"]["step"] == "cancelled"
        assert factory.browser.closed is True
        assert store.current_attempt() is None
        assert store.load_state(n)["failures"] == 0
    finally:
        await supervisor.close()


@pytest.mark.asyncio
async def test_delete_stops_browser_before_removing_linked_account(tmp_path) -> None:
    store, n = _store(tmp_path)
    store.mark_onboarding(n, "done", account_id="account-1")
    factory = FakeFactory()
    supervisor = LocalAutologinSupervisor(store, factory)
    client = LocalAutologinClient(store, supervisor)
    accounts = SimpleNamespace(delete_account=AsyncMock(return_value=True))
    await supervisor.start(n)
    await asyncio.wait_for(factory.started.wait(), timeout=1)

    await client.delete(n, cast(AccountsService, accounts))

    assert factory.browser.closed is True
    accounts.delete_account.assert_awaited_once_with("account-1")
    assert store.get_account(n) is None
    assert store.current_attempt() is None
    await supervisor.close()


@pytest.mark.asyncio
async def test_start_failure_records_only_error_type(tmp_path) -> None:
    store, n = _store(tmp_path)
    factory = FakeFactory(RuntimeError("sensitive browser details"))
    supervisor = LocalAutologinSupervisor(store, factory)
    await supervisor.start(n)
    await asyncio.wait_for(factory.started.wait(), timeout=1)
    for _ in range(100):
        if store.load_state(n).get("state") == "failed":
            break
        await asyncio.sleep(0.01)

    state = store.load_state(n)
    assert state["state"] == "failed"
    assert state["error"] == "RuntimeError"
    assert "sensitive" not in str(state)
    assert store.current_attempt() is None
    await supervisor.close()


@pytest.mark.asyncio
async def test_supervisor_close_stops_owned_task_and_rejects_new_start(tmp_path) -> None:
    store, n = _store(tmp_path)
    factory = FakeFactory()
    supervisor = LocalAutologinSupervisor(store, factory)
    await supervisor.start(n)
    await asyncio.wait_for(factory.started.wait(), timeout=1)

    await supervisor.close()

    assert factory.browser.closed is True
    assert store.load_state(n)["step"] == "cancelled"
    assert store.current_attempt() is None
    with pytest.raises(LocalAutologinConflictError):
        await supervisor.start(n)


@pytest.mark.asyncio
async def test_supervisor_delegates_ready_browser_to_attempt_worker(tmp_path) -> None:
    store, n = _store(tmp_path)
    factory = FakeFactory()
    calls = []

    class Worker:
        def __init__(self, attempt_id: str) -> None:
            self.attempt_id = attempt_id

        async def run(self) -> None:
            calls.append(self.attempt_id)
            store.finish_attempt(n, self.attempt_id, status="done")

    supervisor = LocalAutologinSupervisor(
        store,
        factory,
        worker_factory=lambda account, attempt_id, browser: Worker(attempt_id),
    )
    await supervisor.start(n)
    for _ in range(100):
        if store.load_state(n).get("state") == "done":
            break
        await asyncio.sleep(0.01)

    assert calls and store.load_state(n)["state"] == "done"
    assert factory.browser.closed is True
    assert store.current_attempt() is None
    await supervisor.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (AttemptFailed("bad_password", "Неверный пароль", permanent=True), "failed"),
        (AttemptParked(), "parked"),
        (AttemptFailed("browser_dead", "Окно браузера не отвечает"), "parked"),
        (ConnectionError("browser disconnected"), "parked"),
    ],
)
async def test_supervisor_maps_driver_terminal_states(tmp_path, failure, expected) -> None:
    store, n = _store(tmp_path)
    factory = FakeFactory()

    class Worker:
        async def run(self) -> None:
            if expected == "parked":
                attempt = store.current_attempt()
                assert store.heartbeat_attempt(n, attempt["attempt_id"], status="waiting_owner", step="email_code")
            raise failure

    supervisor = LocalAutologinSupervisor(store, factory, worker_factory=lambda *args: Worker())
    await supervisor.start(n)
    for _ in range(100):
        if store.load_state(n).get("state") == expected:
            break
        await asyncio.sleep(0.01)

    state = store.load_state(n)
    assert state["state"] == expected
    assert state["halt"] is True
    assert state.get("failures", 0) == int(expected == "failed")
    if expected == "parked":
        assert state["step"] == "email_code"
    assert factory.browser.closed is True
    assert store.current_attempt() is None
    await supervisor.close()


@pytest.mark.asyncio
async def test_autopilot_loop_has_one_owner_and_stops_on_close(tmp_path) -> None:
    store, _ = _store(tmp_path)

    class Pilot:
        def __init__(self) -> None:
            self.started = asyncio.Event()

        async def tick(self) -> None:
            self.started.set()

    pilot = Pilot()
    supervisor = LocalAutologinSupervisor(store, sms_pilot=pilot)
    supervisor.start_autopilot()
    task = supervisor._sms_task
    supervisor.start_autopilot()
    assert supervisor._sms_task is task
    await asyncio.wait_for(pilot.started.wait(), timeout=1)

    await supervisor.close()

    assert task is not None and task.done()
    assert supervisor._sms_task is None


@pytest.mark.asyncio
async def test_drain_queue_claims_oldest_queued_record_first(tmp_path) -> None:
    store, first = _store(tmp_path)
    second = _add_record(store, "second@example.org")
    store.enqueue(first)
    store.enqueue(second)
    factory = FakeFactory()
    supervisor = LocalAutologinSupervisor(store, factory, worker_factory=_done_worker_factory(store))
    try:
        report = await supervisor.drain_queue()

        assert report.claimed_n == first
        assert report.attempt_started is True
        assert report.examined == 1
        assert report.blocked_n == ()
        assert _queue_numbers(store) == [second]
        assert store.queue_position(second) == (1, 1)
        await _wait_for_state(store, first, "done")
        assert store.current_attempt() is None
        assert factory.browser.closed is True
    finally:
        await supervisor.close()


@pytest.mark.asyncio
async def test_drain_queue_gate_errors_skip_entries_without_removing_them(tmp_path) -> None:
    store, halted = _store(tmp_path)
    store.save_state(halted, halt=True)
    exhausted = _add_record(store, "exhausted@example.org", failures=3)
    incomplete = _add_record(store, "incomplete@example.org", complete=False)
    healthy = _add_record(store, "healthy@example.org")
    store.enqueue(halted)
    store.enqueue(exhausted)
    store.enqueue(incomplete)
    store.enqueue(healthy)
    factory = FakeFactory()
    supervisor = LocalAutologinSupervisor(store, factory, worker_factory=_done_worker_factory(store))
    try:
        report = await supervisor.drain_queue()

        assert report.claimed_n == healthy
        assert report.attempt_started is True
        assert report.examined == 4
        assert report.blocked_n == (halted, exhausted, incomplete)
        assert _queue_numbers(store) == [halted, exhausted, incomplete]
        await _wait_for_state(store, healthy, "done")
    finally:
        await supervisor.close()


@pytest.mark.asyncio
async def test_drain_queue_defers_while_any_attempt_is_active(tmp_path) -> None:
    store, active = _store(tmp_path)
    queued = _add_record(store, "queued@example.org")
    store.enqueue(queued)
    factory = FakeFactory()
    supervisor = LocalAutologinSupervisor(store, factory)
    try:
        await supervisor.start(active)
        await asyncio.wait_for(factory.started.wait(), timeout=1)

        suppressed = await supervisor.drain_queue()

        assert suppressed.claimed_n is None
        assert suppressed.attempt_started is False
        assert suppressed.examined == 0
        assert suppressed.blocked_n == ()
        assert store.queue_position(queued) == (1, 1)
        assert _queue_numbers(store) == [queued]

        await supervisor.cancel(active)
        resumed = await supervisor.drain_queue(now=time.time() + 120)

        assert resumed.claimed_n == queued
        assert _queue_numbers(store) == []
        # The resumed attempt runs to its own terminal state (the shared fake
        # browser is already closed); close() then has nothing left to cancel.
        await _wait_for_state(store, queued, "failed")
        assert store.current_attempt() is None
    finally:
        await supervisor.close()


@pytest.mark.asyncio
async def test_inactive_provider_prefix_never_starves_the_visible_queue(tmp_path) -> None:
    store, valid = _store(tmp_path)
    registry = store.root / "registry.json"
    data = json.loads(registry.read_text())
    deferred = [{"n": n, "added": 1000 + n} for n in range(2, 2 + _DRAIN_MAX_EXAMINED)]
    for item in deferred:
        data["accounts"][str(item["n"])] = {"n": item["n"], "label": "stored", "provider": "cursor"}
    data["next_id"] = _DRAIN_MAX_EXAMINED + 2
    registry.write_text(json.dumps(data))
    queue = store.root / "queue.json"
    queue.write_text(json.dumps({"items": deferred, "last_start": 0}))
    store.enqueue(valid)
    supervisor = LocalAutologinSupervisor(store, FakeFactory(), worker_factory=_done_worker_factory(store))
    try:
        report = await supervisor.drain_queue()
        assert report.claimed_n == valid
        assert report.examined == 1
        await _wait_for_state(store, valid, "done")
        assert json.loads(queue.read_text())["items"] == deferred
        assert store.queue_items() == []
    finally:
        await supervisor.close()


@pytest.mark.asyncio
async def test_drain_queue_examines_bounded_candidates(tmp_path) -> None:
    store, first = _store(tmp_path)
    store.save_state(first, halt=True)
    store.enqueue(first)
    queued = [first]
    for index in range(_DRAIN_MAX_EXAMINED):
        n = _add_record(store, f"halted-{index}@example.org", halt=True)
        store.enqueue(n)
        queued.append(n)
    supervisor = LocalAutologinSupervisor(store, FakeFactory())

    report = await supervisor.drain_queue()

    assert report.claimed_n is None
    assert report.attempt_started is False
    assert report.examined == _DRAIN_MAX_EXAMINED
    assert report.blocked_n == tuple(queued[:_DRAIN_MAX_EXAMINED])
    assert _queue_numbers(store) == queued
    await supervisor.close()


@pytest.mark.parametrize("remove_head", [False, True])
async def test_drain_reaches_the_first_deferred_record_after_a_blocked_page(tmp_path, remove_head) -> None:
    store, first = _store(tmp_path)
    store.save_state(first, halt=True)
    blocked = [first] + [
        _add_record(store, f"halted-{i}@example.org", failures=3) for i in range(_DRAIN_MAX_EXAMINED - 1)
    ]
    ready = _add_record(store, "ready@example.org")
    next_ready = _add_record(store, "later@example.org")
    for n in [*blocked, ready, next_ready]:
        store.enqueue(n)
    supervisor = LocalAutologinSupervisor(store, FakeFactory(), worker_factory=_done_worker_factory(store))
    try:
        initial = await supervisor.drain_queue()
        assert initial.blocked_n == tuple(blocked)
        assert initial.examined == _DRAIN_MAX_EXAMINED
        if remove_head:
            store.remove_from_queue(blocked.pop(0))
        followup = await supervisor.drain_queue()
        assert followup.claimed_n == ready
        assert followup.examined == 1
        await _wait_for_state(store, ready, "done")
        assert _queue_numbers(store) == [*blocked, next_ready]
    finally:
        await supervisor.close()


async def test_global_start_gap_preserves_the_oldest_ready_entry(tmp_path) -> None:
    store, prior = _store(tmp_path)
    now = time.time()
    claim = store.claim_attempt(prior, now=now)
    assert store.finish_attempt(prior, claim["attempt_id"], status="done", now=now)
    queued = [_add_record(store, f"ready-{i}@example.org") for i in range(_DRAIN_MAX_EXAMINED + 1)]
    for n in queued:
        store.enqueue(n, now=now)
    supervisor = LocalAutologinSupervisor(store, FakeFactory(), worker_factory=_done_worker_factory(store))
    try:
        assert not (await supervisor.drain_queue(now=now + 89.99)).attempt_started
        assert _queue_numbers(store) == queued
        assert (await supervisor.drain_queue(now=now + 90)).claimed_n == queued[0]
        await _wait_for_state(store, queued[0], "done")
        assert _queue_numbers(store) == queued[1:]
    finally:
        await supervisor.close()


async def test_drain_restarts_from_head_after_the_saved_candidate_is_removed(tmp_path) -> None:
    store, first = _store(tmp_path)
    store.save_state(first, halt=True)
    store.enqueue(first)
    for i in range(_DRAIN_MAX_EXAMINED - 1):
        store.enqueue(_add_record(store, f"halted-{i}@example.org", halt=True))
    deferred = _add_record(store, "deferred@example.org")
    store.enqueue(deferred)
    supervisor = LocalAutologinSupervisor(store, FakeFactory(), worker_factory=_done_worker_factory(store))
    try:
        assert not (await supervisor.drain_queue()).attempt_started
        store.remove_from_queue(deferred)
        store.save_state(first, halt=False)
        assert (await supervisor.drain_queue()).claimed_n == first
        await _wait_for_state(store, first, "done")
        assert store.load_state(deferred).get("last_attempt") is None
    finally:
        await supervisor.close()


async def test_immediate_cancel_releases_lease_before_worker_start(tmp_path) -> None:
    store, n = _store(tmp_path)
    factory = FakeFactory()
    supervisor = LocalAutologinSupervisor(store, factory)
    client = LocalAutologinClient(store, supervisor)
    try:
        claim = await supervisor.start(n)
        cancelled = await client.request("POST", f"/accounts/{n}/autologin/cancel")
        assert not factory.started.is_set()
        assert store.current_attempt() is None
        assert cancelled["auto"]["step"] == "cancelled"
        assert cancelled["auto"]["failures"] == 0
        assert n not in supervisor._attempts
        replacement = await supervisor.start(n)
        assert not store.finish_attempt(n, claim["attempt_id"], status="done")
        assert store.current_attempt() == {"n": n, "attempt_id": replacement["attempt_id"]}
        await asyncio.wait_for(factory.started.wait(), timeout=1)
    finally:
        await supervisor.close()


async def test_drain_skips_an_unreadable_profile_without_losing_its_queue_entry(tmp_path) -> None:
    store, broken = _store(tmp_path)
    healthy = _add_record(store, "healthy@example.org")
    store.enqueue(broken)
    store.enqueue(healthy)
    private_file = store.root / "credentials" / f"acc{broken}.enc"
    private_file.write_bytes(b"corrupt-test-fixture")
    supervisor = LocalAutologinSupervisor(store, FakeFactory(), worker_factory=_done_worker_factory(store))
    try:
        result = await supervisor.drain_queue()
        assert result.blocked_n == (broken,)
        assert result.claimed_n == healthy
        await _wait_for_state(store, healthy, "done")
        assert _queue_numbers(store) == [broken]
        assert private_file.read_bytes() == b"corrupt-test-fixture"
    finally:
        await supervisor.close()


@pytest.mark.asyncio
async def test_drain_queue_rejected_without_worker_or_after_close(tmp_path) -> None:
    store, _ = _store(tmp_path)
    factoryless = LocalAutologinSupervisor(store)

    assert factoryless.start_relogin_scheduler(FakeScheduler()) is False
    assert factoryless._relogin_task is None
    with pytest.raises(LocalAutologinConflictError):
        await factoryless.drain_queue()

    supervisor = LocalAutologinSupervisor(store, FakeFactory())
    assert supervisor.start_relogin_scheduler(FakeScheduler()) is True
    await supervisor.close()
    with pytest.raises(LocalAutologinConflictError):
        await supervisor.drain_queue()


class FakeScheduler:
    def __init__(self) -> None:
        self.ticks = 0
        self.first_tick = asyncio.Event()

    async def tick(self) -> None:
        self.ticks += 1
        self.first_tick.set()


@pytest.mark.asyncio
async def test_relogin_loop_single_owner_and_shutdown_cancels(tmp_path) -> None:
    store, _ = _store(tmp_path)
    scheduler = FakeScheduler()
    supervisor = LocalAutologinSupervisor(store, FakeFactory(), worker_factory=_done_worker_factory(store))
    try:
        assert supervisor.start_relogin_scheduler(scheduler, interval=0.01) is True
        task = supervisor._relogin_task
        supervisor.start_relogin_scheduler(scheduler, interval=0.01)
        assert supervisor._relogin_task is task
        await asyncio.wait_for(scheduler.first_tick.wait(), timeout=1)

        ticks_before_close = scheduler.ticks
        await supervisor.close()
        await asyncio.sleep(0.05)

        assert task is not None and task.done()
        assert supervisor._relogin_task is None
        assert scheduler.ticks == ticks_before_close
    finally:
        await supervisor.close()


@pytest.mark.asyncio
async def test_startup_recovers_only_stale_owned_attempt(tmp_path) -> None:
    store, n = _store(tmp_path)
    store.claim_attempt(n, manual=True)
    store.save_state(n, failures=2)
    factory = FakeFactory()
    factory.cleanup_stale = AsyncMock(return_value=True)
    supervisor = LocalAutologinSupervisor(store, factory)

    assert await supervisor.reconcile_startup() is True

    factory.cleanup_stale.assert_awaited_once_with(n)
    state = store.load_state(n)
    assert state["state"] == "failed"
    assert state["step"] == "cancelled"
    assert state["failures"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("startup", [False, True])
async def test_interrupted_email_challenge_stays_in_manual_recovery(tmp_path, startup: bool) -> None:
    store, n = _store(tmp_path)
    factory = FakeFactory()
    supervisor = LocalAutologinSupervisor(store, factory)
    try:
        if startup:
            store.claim_attempt(n, manual=True)
        else:
            await supervisor.start(n)
            await asyncio.wait_for(factory.started.wait(), timeout=1)
        store.save_state(n, state="need_help", step="email_code", failures=1)
        if startup:
            assert await supervisor.reconcile_startup()
        else:
            await supervisor.cancel(n)
            assert factory.browser.closed
        assert store.current_attempt() is None
        state = store.load_state(n)
        assert (state["state"], state["step"], state["halt"], state["failures"]) == ("parked", "email_code", True, 1)
    finally:
        await supervisor.close()


@pytest.mark.asyncio
async def test_startup_cleanup_failure_preserves_active_gate(tmp_path) -> None:
    store, n = _store(tmp_path)
    store.claim_attempt(n, manual=True)
    factory = FakeFactory()
    factory.cleanup_stale = AsyncMock(return_value=False)
    supervisor = LocalAutologinSupervisor(store, factory)

    assert await supervisor.reconcile_startup() is False

    assert store.current_attempt() is not None
    assert store.load_state(n)["state"] == "running"
    factory.cleanup_stale.assert_awaited_once_with(n)


@pytest.mark.asyncio
async def test_startup_without_active_attempt_does_not_touch_browsers(tmp_path) -> None:
    store, _ = _store(tmp_path)
    factory = FakeFactory()
    factory.cleanup_stale = AsyncMock(return_value=True)
    supervisor = LocalAutologinSupervisor(store, factory)

    assert await supervisor.reconcile_startup() is True

    factory.cleanup_stale.assert_not_awaited()


@pytest.mark.asyncio
async def test_startup_recovers_expired_running_state_without_current_lease(tmp_path) -> None:
    store, n = _store(tmp_path)
    store.claim_attempt(n, manual=True)
    store.save_state(n, failures=2)
    store._write_json(store._path("state", n), {**store.load_state(n), "updated": 0})
    assert store.current_attempt() is None
    assert [item["n"] for item in store.stale_active_attempts()] == [n]
    factory = FakeFactory()
    factory.cleanup_stale = AsyncMock(return_value=True)
    supervisor = LocalAutologinSupervisor(store, factory)

    assert await supervisor.reconcile_startup() is True

    factory.cleanup_stale.assert_awaited_once_with(n)
    state = store.load_state(n)
    assert state["state"] == "failed"
    assert state["step"] == "cancelled"
    assert state["failures"] == 2


@pytest.mark.asyncio
async def test_expired_running_cleanup_failure_keeps_stale_state(tmp_path) -> None:
    store, n = _store(tmp_path)
    store.claim_attempt(n, manual=True)
    store._write_json(store._path("state", n), {**store.load_state(n), "updated": 0})
    factory = FakeFactory()
    factory.cleanup_stale = AsyncMock(return_value=False)
    supervisor = LocalAutologinSupervisor(store, factory)

    assert await supervisor.reconcile_startup() is False

    assert store.load_state(n)["state"] == "running"
    assert [item["n"] for item in store.stale_active_attempts()] == [n]
