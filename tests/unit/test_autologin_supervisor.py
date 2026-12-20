from __future__ import annotations

import asyncio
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
from app.modules.autologin.local.supervisor import LocalAutologinSupervisor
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

    async def start(self, n: int, attempt_id: str, profile_dir):
        self.started.set()
        if self.error is not None:
            raise self.error
        return self.browser


def _store(tmp_path):
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account("first@example.org")
    store.save_credentials(
        n,
        email="first@example.org",
        password="test-password-not-a-real-credential",
        totp_secret="JBSWY3DPEHPK3PXP",
    )
    return store, n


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
    ],
)
async def test_supervisor_maps_driver_terminal_states(tmp_path, failure, expected) -> None:
    store, n = _store(tmp_path)
    factory = FakeFactory()

    class Worker:
        async def run(self) -> None:
            raise failure

    supervisor = LocalAutologinSupervisor(store, factory, worker_factory=lambda *args: Worker())
    await supervisor.start(n)
    for _ in range(100):
        if store.load_state(n).get("state") == expected:
            break
        await asyncio.sleep(0.01)

    state = store.load_state(n)
    assert state["state"] == expected
    assert bool(state.get("halt")) is (expected == "failed")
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
