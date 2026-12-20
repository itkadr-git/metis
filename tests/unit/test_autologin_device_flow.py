from __future__ import annotations

import asyncio
import base64
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet

from app.core.auth import parse_auth_json
from app.core.clients.oauth import DeviceCode, OAuthError, OAuthTokens
from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.device_flow import LocalDeviceOAuthFlow, auth_file_bytes
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore

pytestmark = pytest.mark.unit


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


def _id_token() -> str:
    payload = (
        base64.urlsafe_b64encode(
            json.dumps({"https://api.openai.com/auth": {"chatgpt_account_id": "workspace-1"}}).encode()
        )
        .decode()
        .rstrip("=")
    )
    return f"header.{payload}.signature"


def _device() -> DeviceCode:
    return DeviceCode(
        verification_url="https://auth.openai.com/codex/device",
        user_code="PUBLIC-CODE",
        device_auth_id="transient-device-id",
        interval_seconds=2,
        expires_in_seconds=60,
    )


def _tokens() -> OAuthTokens:
    return OAuthTokens(access_token="access-test", refresh_token="refresh-test", id_token=_id_token())


@pytest.mark.asyncio
async def test_device_flow_publishes_public_metadata_and_returns_nested_auth(tmp_path) -> None:
    store, n = _store(tmp_path)
    attempt = store.claim_attempt(n, manual=True)["attempt_id"]
    request = AsyncMock(return_value=_device())
    exchange = AsyncMock(side_effect=[None, _tokens()])
    sleeps = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    flow = LocalDeviceOAuthFlow(store, request_code=request, exchange_code=exchange, sleep=sleep)
    device = await flow.start(n, attempt, allow_direct_egress=True)
    state = store.load_state(n)
    assert state["verification_url"] == "https://auth.openai.com/codex/device"
    assert state["user_code"] == "PUBLIC-CODE"
    assert "device_auth_id" not in state
    assert "transient-device-id" not in json.dumps(state)

    raw = await flow.poll(n, attempt, device, allow_direct_egress=True)
    auth = parse_auth_json(raw)
    assert auth.tokens.account_id == "workspace-1"
    assert auth.tokens.access_token == "access-test"
    assert auth.tokens.refresh_token == "refresh-test"
    assert auth.last_refresh_at is not None
    assert sleeps == [2]
    request.assert_awaited_once_with(route=None, allow_direct_egress=True)
    assert exchange.await_args_list[0].kwargs["device_auth_id"] == "transient-device-id"


@pytest.mark.asyncio
async def test_device_tokens_are_discarded_after_attempt_replacement(tmp_path) -> None:
    store, n = _store(tmp_path)
    attempt = store.claim_attempt(n, manual=True)["attempt_id"]
    flow = LocalDeviceOAuthFlow(
        store,
        request_code=AsyncMock(return_value=_device()),
        exchange_code=AsyncMock(),
    )
    device = await flow.start(n, attempt)
    replacement = None

    async def exchange_after_replacement(**kwargs):
        nonlocal replacement
        assert store.finish_attempt(n, attempt, status="failed", step="cancelled")
        replacement = store.claim_attempt(n, manual=True)["attempt_id"]
        return _tokens()

    flow._exchange_code = exchange_after_replacement
    with pytest.raises(LocalAutologinConflictError):
        await flow.poll(n, attempt, device)

    assert replacement is not None
    assert store.current_attempt() == {"n": n, "attempt_id": replacement}
    assert store.view_onboarding(n) is None
    assert store.load_state(n)["state"] == "running"


@pytest.mark.asyncio
async def test_device_request_cancellation_does_not_publish_code(tmp_path) -> None:
    store, n = _store(tmp_path)
    attempt = store.claim_attempt(n, manual=True)["attempt_id"]

    async def pending_request(**kwargs):
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    flow = LocalDeviceOAuthFlow(store, request_code=pending_request)
    task = asyncio.create_task(flow.start(n, attempt))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    state = store.load_state(n)
    assert state.get("user_code") is None
    assert store.current_attempt() == {"n": n, "attempt_id": attempt}


@pytest.mark.asyncio
async def test_device_flow_expires_without_account_output(tmp_path) -> None:
    store, n = _store(tmp_path)
    attempt = store.claim_attempt(n, manual=True)["attempt_id"]
    exchange = AsyncMock()
    flow = LocalDeviceOAuthFlow(store, exchange_code=exchange)
    device = DeviceCode(
        verification_url="https://auth.openai.com/codex/device",
        user_code="PUBLIC-CODE",
        device_auth_id="transient-device-id",
        interval_seconds=0,
        expires_in_seconds=0,
    )

    with pytest.raises(OAuthError, match="Device code expired"):
        await flow.poll(n, attempt, device)
    exchange.assert_not_awaited()
    assert store.view_onboarding(n) is None


@pytest.mark.asyncio
async def test_poll_keeps_the_expiry_published_at_start(tmp_path) -> None:
    store, n = _store(tmp_path)
    attempt = store.claim_attempt(n, manual=True)["attempt_id"]
    now = 1000.0
    exchange = AsyncMock(return_value=None)

    def clock() -> float:
        return now

    async def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    flow = LocalDeviceOAuthFlow(
        store,
        request_code=AsyncMock(return_value=_device()),
        exchange_code=exchange,
        clock=clock,
        sleep=sleep,
    )
    device = await flow.start(n, attempt)
    now += 30
    with pytest.raises(OAuthError, match="Device code expired"):
        await flow.poll(n, attempt, device)

    assert exchange.await_count == 15


def test_auth_file_uses_nested_tokens_and_fixed_refresh_time() -> None:
    now = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)
    raw = auth_file_bytes(_tokens(), now=now)
    auth = parse_auth_json(raw)
    assert auth.tokens.account_id == "workspace-1"
    assert auth.last_refresh_at == now
    assert auth.openai_api_key is None
