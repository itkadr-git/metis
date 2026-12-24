from __future__ import annotations

import asyncio

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.store import LocalAutologinStore
from app.modules.autologin.local.supervisor import (
    LocalAutologinSupervisor,
    _provider_browser_hosts,
)

pytestmark = pytest.mark.unit

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
SECRET = "JBSWY3DPEHPK3PXP"


class RecordingBrowser:
    def __init__(self) -> None:
        self.closed = asyncio.Event()

    async def wait(self) -> None:
        await self.closed.wait()

    async def close(self) -> None:
        self.closed.set()


class RecordingFactory:
    def __init__(self) -> None:
        self.hosts_by_record: dict[int, tuple[str, ...] | None] = {}

    async def start(self, n: int, attempt_id: str, profile_dir, *, allowed_hosts=None):
        self.hosts_by_record[n] = allowed_hosts
        return RecordingBrowser()


class DoneWorker:
    def __init__(self, store: LocalAutologinStore, n: int, attempt_id: str) -> None:
        self.store = store
        self.n = n
        self.attempt_id = attempt_id

    async def run(self) -> None:
        self.store.finish_attempt(self.n, self.attempt_id, status="done")


def _store(tmp_path) -> LocalAutologinStore:
    return LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))


def _add_record(store: LocalAutologinStore, *, provider: str) -> int:
    n = store.create_account(EMAIL, provider=provider)
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    if provider == "openai":
        store.save_credentials(n, totp_secret=SECRET)
    return n


def test_provider_browser_hosts_mapping() -> None:
    assert _provider_browser_hosts("grok") == ("accounts.x.ai", "auth.x.ai")
    assert _provider_browser_hosts("openai") is None
    assert _provider_browser_hosts("unknown") is None


@pytest.mark.asyncio
async def test_grok_attempt_launches_the_browser_with_xai_hosts(tmp_path) -> None:
    store = _store(tmp_path)
    n = _add_record(store, provider="grok")
    factory = RecordingFactory()
    supervisor = LocalAutologinSupervisor(store, factory, worker_factory=lambda n, a, b: DoneWorker(store, n, a))

    await supervisor.start(n)
    task = supervisor._attempts[n].task
    assert task is not None
    await asyncio.wait_for(task, timeout=5)

    assert factory.hosts_by_record[n] == ("accounts.x.ai", "auth.x.ai")
    assert store.load_state(n)["state"] == "done"


@pytest.mark.asyncio
async def test_openai_attempt_keeps_the_default_allowlist(tmp_path) -> None:
    store = _store(tmp_path)
    n = _add_record(store, provider="openai")
    factory = RecordingFactory()
    supervisor = LocalAutologinSupervisor(store, factory, worker_factory=lambda n, a, b: DoneWorker(store, n, a))

    await supervisor.start(n)
    task = supervisor._attempts[n].task
    assert task is not None
    await asyncio.wait_for(task, timeout=5)

    assert factory.hosts_by_record[n] is None
    assert store.load_state(n)["state"] == "done"


class DirectWorker:
    def __init__(self, store: LocalAutologinStore, n: int, attempt_id: str, *, direct_success: bool) -> None:
        self.store = store
        self.n = n
        self.attempt_id = attempt_id
        self.direct_success = direct_success
        self.direct_calls = 0
        self.browser_calls = 0

    async def run_direct(self) -> bool:
        self.direct_calls += 1
        if self.direct_success:
            self.store.finish_attempt(self.n, self.attempt_id, status="done")
        return self.direct_success

    async def run_browser(self) -> None:
        self.browser_calls += 1
        self.store.finish_attempt(self.n, self.attempt_id, status="done")


@pytest.mark.asyncio
async def test_direct_grok_success_does_not_start_chromium(tmp_path) -> None:
    store = _store(tmp_path)
    n = _add_record(store, provider="grok")
    factory = RecordingFactory()
    workers = []

    def worker_factory(n, attempt_id, _browser):
        worker = DirectWorker(store, n, attempt_id, direct_success=True)
        workers.append(worker)
        return worker

    supervisor = LocalAutologinSupervisor(store, factory, worker_factory=worker_factory)

    await supervisor.start(n)
    task = supervisor._attempts[n].task
    assert task is not None
    await asyncio.wait_for(task, timeout=5)

    assert workers[0].direct_calls == 1
    assert workers[0].browser_calls == 0
    assert factory.hosts_by_record == {}
    assert store.load_state(n)["state"] == "done"


@pytest.mark.asyncio
async def test_direct_grok_failure_falls_back_to_chromium(tmp_path) -> None:
    store = _store(tmp_path)
    n = _add_record(store, provider="grok")
    factory = RecordingFactory()
    workers = []

    def worker_factory(n, attempt_id, _browser):
        worker = DirectWorker(store, n, attempt_id, direct_success=False)
        workers.append(worker)
        return worker

    supervisor = LocalAutologinSupervisor(store, factory, worker_factory=worker_factory)

    await supervisor.start(n)
    task = supervisor._attempts[n].task
    assert task is not None
    await asyncio.wait_for(task, timeout=5)

    assert len(workers) == 2
    assert workers[0].direct_calls == 1
    assert workers[1].direct_calls == 0
    assert workers[1].browser_calls == 1
    assert factory.hosts_by_record[n] == ("accounts.x.ai", "auth.x.ai")
    assert store.load_state(n)["state"] == "done"
