from __future__ import annotations

import asyncio

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.cursor_worker import CURSOR_BROWSER_HOSTS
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
    assert _provider_browser_hosts("cursor") == CURSOR_BROWSER_HOSTS
    assert _provider_browser_hosts("github_copilot") == ("github.com",)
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


@pytest.mark.asyncio
async def test_cursor_attempt_launches_the_browser_with_cursor_hosts(tmp_path) -> None:
    store = _store(tmp_path)
    n = _add_record(store, provider="cursor")
    factory = RecordingFactory()
    supervisor = LocalAutologinSupervisor(store, factory, worker_factory=lambda n, a, b: DoneWorker(store, n, a))

    await supervisor.start(n)
    task = supervisor._attempts[n].task
    assert task is not None
    await asyncio.wait_for(task, timeout=5)

    assert factory.hosts_by_record[n] == CURSOR_BROWSER_HOSTS
    assert store.load_state(n)["state"] == "done"


@pytest.mark.asyncio
async def test_gemini_attempt_launches_the_browser_with_google_hosts(tmp_path) -> None:
    store = _store(tmp_path)
    n = _add_record(store, provider="gemini")
    factory = RecordingFactory()
    supervisor = LocalAutologinSupervisor(store, factory, worker_factory=lambda n, a, b: DoneWorker(store, n, a))

    await supervisor.start(n)
    task = supervisor._attempts[n].task
    assert task is not None
    await asyncio.wait_for(task, timeout=5)

    assert factory.hosts_by_record[n] == ("accounts.google.com", "codeassist.google.com")
    assert store.load_state(n)["state"] == "done"


def test_provider_browser_hosts_mapping_includes_gemini() -> None:
    from app.modules.autologin.local.gemini_worker import GEMINI_BROWSER_HOSTS

    assert _provider_browser_hosts("gemini") == GEMINI_BROWSER_HOSTS


@pytest.mark.asyncio
async def test_antigravity_attempt_launches_the_browser_with_google_hosts(tmp_path) -> None:
    from app.modules.autologin.local.antigravity_worker import ANTIGRAVITY_BROWSER_HOSTS

    store = _store(tmp_path)
    n = _add_record(store, provider="antigravity")
    factory = RecordingFactory()
    supervisor = LocalAutologinSupervisor(store, factory, worker_factory=lambda n, a, b: DoneWorker(store, n, a))

    await supervisor.start(n)
    task = supervisor._attempts[n].task
    assert task is not None
    await asyncio.wait_for(task, timeout=5)

    assert factory.hosts_by_record[n] == ANTIGRAVITY_BROWSER_HOSTS == ("accounts.google.com",)
    assert store.load_state(n)["state"] == "done"


def test_provider_browser_hosts_mapping_includes_antigravity() -> None:
    from app.modules.autologin.local.antigravity_worker import ANTIGRAVITY_BROWSER_HOSTS

    assert _provider_browser_hosts("antigravity") == ANTIGRAVITY_BROWSER_HOSTS
