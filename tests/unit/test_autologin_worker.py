from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet

from app.core.clients.oauth import DeviceCode
from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore
from app.modules.autologin.local.worker import AttemptWorker

pytestmark = pytest.mark.unit


class FakeOAuth:
    def __init__(
        self,
        *,
        forever: bool = False,
        before_return: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.forever = forever
        self.before_return = before_return
        self.started = asyncio.Event()
        self.finished = False
        self.calls = []

    async def start(self, n, attempt_id, **kwargs):
        self.calls.append(kwargs)
        return DeviceCode("https://auth.openai.com/codex/device", "PUBLIC-CODE", "device-id", 1, 60)

    async def poll(self, n, attempt_id, device, **kwargs):
        self.started.set()
        self.calls.append(kwargs)
        try:
            if self.forever:
                await asyncio.Event().wait()
            if self.before_return is not None:
                await self.before_return()
            return b"auth-bytes"
        finally:
            self.finished = True


class FakeDriver:
    def __init__(self, error: Exception | None = None, wait_for: asyncio.Event | None = None) -> None:
        self.error = error
        self.wait_for = wait_for
        self.ran = False

    async def run(self) -> None:
        self.ran = True
        if self.wait_for is not None:
            await self.wait_for.wait()
        if self.error is not None:
            raise self.error


def _attempt(tmp_path):
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account("first@example.org")
    store.save_credentials(
        n,
        email="first@example.org",
        password="test-password-not-a-real-credential",
        totp_secret="JBSWY3DPEHPK3PXP",
    )
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    return store, n, attempt_id


@pytest.mark.asyncio
async def test_worker_imports_tokens_before_marking_done(tmp_path) -> None:
    store, n, attempt_id = _attempt(tmp_path)
    oauth = FakeOAuth()
    driver = FakeDriver()
    onboard = AsyncMock(side_effect=lambda raw: store.mark_onboarding(n, "done", account_id="account-1"))

    await AttemptWorker(store, n, attempt_id, oauth, lambda code: driver, onboard).run()

    assert driver.ran is True
    assert oauth.finished is True
    onboard.assert_awaited_once_with(b"auth-bytes")
    assert store.view_onboarding(n)["account_id"] == "account-1"
    assert store.load_state(n)["state"] == "done"
    assert store.current_attempt() is None


@pytest.mark.asyncio
async def test_driver_failure_cancels_and_awaits_oauth_polling(tmp_path) -> None:
    store, n, attempt_id = _attempt(tmp_path)
    oauth = FakeOAuth(forever=True)
    onboard = AsyncMock()

    with pytest.raises(RuntimeError, match="driver failed"):
        await AttemptWorker(
            store,
            n,
            attempt_id,
            oauth,
            lambda code: FakeDriver(RuntimeError("driver failed"), wait_for=oauth.started),
            onboard,
        ).run()

    assert oauth.finished is True
    onboard.assert_not_awaited()
    assert store.current_attempt() == {"n": n, "attempt_id": attempt_id}
    assert store.finish_attempt(n, attempt_id, status="failed")


@pytest.mark.asyncio
async def test_stale_tokens_never_reach_onboarding(tmp_path) -> None:
    store, n, attempt_id = _attempt(tmp_path)
    replacement = None

    async def replace_attempt() -> None:
        nonlocal replacement
        assert store.finish_attempt(n, attempt_id, status="failed", step="cancelled")
        replacement = store.claim_attempt(n, manual=True)["attempt_id"]

    oauth = FakeOAuth(before_return=replace_attempt)
    onboard = AsyncMock()
    worker = AttemptWorker(store, n, attempt_id, oauth, lambda code: FakeDriver(), onboard)

    with pytest.raises(LocalAutologinConflictError):
        await worker.run()

    assert replacement is not None
    assert oauth.finished is True
    onboard.assert_not_awaited()
    assert store.view_onboarding(n)["state"] == "pending"
    assert store.load_state(n)["state"] == "running"
    assert store.current_attempt() == {"n": n, "attempt_id": replacement}
    assert store.finish_attempt(n, replacement, status="failed")


@pytest.mark.asyncio
async def test_worker_uses_route_resolver_and_allows_only_routeless_direct_oauth(tmp_path) -> None:
    store, n, attempt_id = _attempt(tmp_path)
    oauth = FakeOAuth()
    onboard = AsyncMock()
    resolve = AsyncMock(return_value=None)
    worker = AttemptWorker(
        store,
        n,
        attempt_id,
        oauth,
        lambda code: FakeDriver(),
        onboard,
        route_resolver=resolve,
        allow_direct_egress=True,
    )

    await worker.run()

    resolve.assert_awaited_once_with()
    assert [call["allow_direct_egress"] for call in oauth.calls] == [True, True]
    assert all(call["route"] is None for call in oauth.calls)
