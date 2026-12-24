from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import aiohttp
import pytest
from cryptography.fernet import Fernet
from multidict import CIMultiDict

from app.core.clients.xai_oauth import XaiDeviceCode, XaiTokens
from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.driver import AttemptFailed
from app.modules.autologin.local.grok_password import (
    GrokPasswordClient,
    GrokPasswordFallbackError,
    GrokPasswordFirstWorker,
    GrokPasswordLoginError,
    YesCaptchaSolver,
)
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore

pytestmark = pytest.mark.unit


class FakeResponse:
    def __init__(self, status=200, body="", headers=None):
        self.status = status
        self._body = body
        self.headers = CIMultiDict(headers or {})

    async def text(self):
        return self._body

    async def json(self, content_type=None):
        return json.loads(self._body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None


class FakeCookieJar:
    def __init__(self):
        self.values = []

    def update_cookies(self, values, url):
        self.values.append((values, str(url)))


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.cookie_jar = FakeCookieJar()

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if not self.responses:
            raise AssertionError("unexpected request")
        return self.responses.pop(0)

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        if not self.responses:
            raise AssertionError("unexpected post")
        return self.responses.pop(0)


class FakeSolver:
    async def solve(self):
        return "turnstile"


def _device():
    return XaiDeviceCode(
        device_code="device",
        user_code="USER",
        verification_url="https://auth.x.ai/oauth2/device/complete",
        verification_url_complete="https://auth.x.ai/oauth2/device/complete",
        interval_seconds=1,
        expires_in_seconds=90,
    )


def _tokens():
    return XaiTokens(access_token="access", refresh_token="refresh", expires_at=None, scope="scope", id_token=None)


def _store(tmp_path):
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account("seat@example.org", provider="grok")
    store.save_credentials(n, email="seat@example.org", password="password")
    return store, n


async def test_password_client_converts_sso_through_official_device_flow() -> None:
    session = FakeSession(
        [
            FakeResponse(body=json.dumps({"cookieSetterUrl": "https://accounts.x.ai/cookie"})),
            FakeResponse(headers={"Set-Cookie": "sso=sso-value; Path=/; HttpOnly"}),
            FakeResponse(),
            FakeResponse(),
            FakeResponse(status=302, headers={"Location": "https://auth.x.ai/oauth2/device/consent"}),
            FakeResponse(body='<input type="hidden" name="consent_token" value="consent-token">'),
            FakeResponse(status=302, headers={"Location": "https://auth.x.ai/oauth2/device/done"}),
            FakeResponse(),
        ]
    )
    captured = {}

    async def device_code(**kwargs):
        captured.update(kwargs)
        return _device()

    async def token_poll(**kwargs):
        return _tokens()

    client = GrokPasswordClient(
        cast(aiohttp.ClientSession, session), "key", solver=FakeSolver(), device_code=device_code, token_poll=token_poll
    )
    result = await client.authorize("seat@example.org", "password")

    assert result.access_token == "access"
    assert "conversations:read conversations:write" in captured["scope"]
    assert captured["allow_direct_egress"] is True
    approve = next(call for call in session.calls if call[1].endswith("/oauth2/device/approve"))
    assert approve[2]["data"]["consent_token"] == "consent-token"
    assert session.cookie_jar.values == [
        ({"sso": "sso-value"}, "https://accounts.x.ai/"),
        ({"sso": "sso-value"}, "https://auth.x.ai/"),
    ]


async def test_password_client_rejects_credentials_without_fallback_error() -> None:
    session = FakeSession([FakeResponse(status=403, body=json.dumps({"error": "invalid credentials"}))])
    client = GrokPasswordClient(cast(aiohttp.ClientSession, session), "key", solver=FakeSolver())
    with pytest.raises(GrokPasswordLoginError) as caught:
        await client.authorize("seat@example.org", "password")
    assert caught.value.permanent is True
    assert caught.value.code == "bad_password"


async def test_yescaptcha_solver_polls_until_ready() -> None:
    session = FakeSession(
        [
            FakeResponse(body=json.dumps({"errorId": 0, "taskId": "task"})),
            FakeResponse(body=json.dumps({"errorId": 0, "status": "processing"})),
            FakeResponse(body=json.dumps({"errorId": 0, "status": "ready", "solution": {"token": "solved"}})),
        ]
    )
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)

    token = await YesCaptchaSolver(cast(aiohttp.ClientSession, session), "key", sleep=sleep).solve()

    assert token == "solved"
    assert len(session.calls) == 3
    assert sleeps == [5.0, 5.0]


async def test_yescaptcha_solver_stops_at_deadline() -> None:
    session = FakeSession(
        [
            FakeResponse(body=json.dumps({"errorId": 0, "taskId": "task"})),
            FakeResponse(body=json.dumps({"errorId": 0, "status": "processing"})),
        ]
    )
    moments = iter([0.0, 0.0, 91.0])

    async def no_sleep(_):
        return None

    with pytest.raises(GrokPasswordFallbackError) as caught:
        await YesCaptchaSolver(
            cast(aiohttp.ClientSession, session), "secret-key", sleep=no_sleep, clock=lambda: next(moments)
        ).solve()

    assert caught.value.code == "captcha_timeout"
    assert "secret-key" not in str(caught.value)


async def test_worker_uses_browser_without_key(tmp_path) -> None:
    store, n = _store(tmp_path)
    attempt = store.claim_attempt(n, manual=True)
    fallback = SimpleNamespace(run=AsyncMock())
    worker = GrokPasswordFirstWorker(store, n, attempt["attempt_id"], fallback)

    await worker.run()

    fallback.run.assert_awaited_once()


async def test_worker_falls_back_after_direct_failure(tmp_path) -> None:
    store, n = _store(tmp_path)
    store.update_sms_settings(yescaptcha_key="key")
    attempt = store.claim_attempt(n, manual=True)
    fallback = SimpleNamespace(run=AsyncMock())
    client = SimpleNamespace(authorize=AsyncMock(side_effect=GrokPasswordFallbackError("captcha", "failed")))
    worker = GrokPasswordFirstWorker(store, n, attempt["attempt_id"], fallback, client_factory=lambda _: client)

    await worker.run()

    fallback.run.assert_awaited_once()
    assert store.load_state(n)["state"] != "done"


async def test_worker_rejects_password_without_browser_retry(tmp_path) -> None:
    store, n = _store(tmp_path)
    store.update_sms_settings(yescaptcha_key="key")
    attempt = store.claim_attempt(n, manual=True)
    fallback = SimpleNamespace(run=AsyncMock())
    client = SimpleNamespace(
        authorize=AsyncMock(side_effect=GrokPasswordLoginError("bad_password", "bad credentials", permanent=True))
    )
    worker = GrokPasswordFirstWorker(store, n, attempt["attempt_id"], fallback, client_factory=lambda _: client)

    with pytest.raises(AttemptFailed) as caught:
        await worker.run()

    assert caught.value.permanent is True
    fallback.run.assert_not_awaited()


async def test_worker_finishes_owned_direct_login(tmp_path) -> None:
    store, n = _store(tmp_path)
    store.update_sms_settings(yescaptcha_key="key")
    attempt = store.claim_attempt(n, manual=True)
    fallback = SimpleNamespace(run=AsyncMock())
    client = SimpleNamespace(authorize=AsyncMock(return_value=_tokens()))
    worker = GrokPasswordFirstWorker(store, n, attempt["attempt_id"], fallback, client_factory=lambda _: client)
    worker._persist = AsyncMock(
        return_value=json.dumps({"provider": "grok", "account_key": "subject", "account_created": True}).encode()
    )
    worker._sync_catalog = AsyncMock()

    await worker.run()

    assert store.load_state(n)["state"] == "done"
    assert store.view_onboarding(n)["state"] == "done"
    worker._sync_catalog.assert_awaited_once_with("subject")
    fallback.run.assert_not_awaited()


async def test_worker_cancellation_has_no_late_success(tmp_path) -> None:
    store, n = _store(tmp_path)
    store.update_sms_settings(yescaptcha_key="key")
    attempt = store.claim_attempt(n, manual=True)
    fallback = SimpleNamespace(run=AsyncMock())
    client = SimpleNamespace(authorize=AsyncMock(side_effect=asyncio.CancelledError()))
    worker = GrokPasswordFirstWorker(store, n, attempt["attempt_id"], fallback, client_factory=lambda _: client)

    with pytest.raises(asyncio.CancelledError):
        await worker.run()

    assert store.load_state(n)["state"] != "done"
    fallback.run.assert_not_awaited()


async def test_persist_uses_existing_encrypted_onboarding(tmp_path, monkeypatch) -> None:
    store, n = _store(tmp_path)
    attempt = store.claim_attempt(n, manual=True)
    fallback = SimpleNamespace(run=AsyncMock())
    worker = GrokPasswordFirstWorker(store, n, attempt["attempt_id"], fallback)
    captured = {}

    class Service:
        async def onboard_account(self, request):
            captured["request"] = request
            return SimpleNamespace(created=True)

    class SessionContext:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *args):
            return None

    monkeypatch.setattr("app.modules.autologin.local.grok_password.get_background_session", SessionContext)
    monkeypatch.setattr("app.modules.autologin.local.grok_password.ProviderAccountRepository", lambda *args: object())
    monkeypatch.setattr(
        "app.modules.autologin.local.grok_password.ProviderAccountOnboardingService", lambda _: Service()
    )
    payload = base64.urlsafe_b64encode(json.dumps({"sub": "subject", "email": "seat@example.org"}).encode()).rstrip(
        b"="
    )
    tokens = XaiTokens(
        access_token=f"header.{payload.decode()}.signature",
        refresh_token="refresh",
        expires_at=None,
        scope="scope",
        id_token=None,
    )

    raw = await worker._persist(tokens)
    result = json.loads(raw)

    assert result["account_key"] == "subject"
    assert captured["request"].access_token == tokens.access_token
    assert captured["request"].refresh_token == "refresh"


async def test_worker_rejects_replaced_attempt_before_success(tmp_path) -> None:
    store, n = _store(tmp_path)
    store.update_sms_settings(yescaptcha_key="key")
    attempt = store.claim_attempt(n, manual=True)
    fallback = SimpleNamespace(run=AsyncMock())
    client = SimpleNamespace(authorize=AsyncMock(return_value=_tokens()))
    worker = GrokPasswordFirstWorker(store, n, attempt["attempt_id"], fallback, client_factory=lambda _: client)
    store.finish_attempt(n, attempt["attempt_id"], status="failed", step="cancelled")
    worker._persist = AsyncMock(return_value=b"{}")

    with pytest.raises(LocalAutologinConflictError):
        await worker.run()

    worker._persist.assert_not_awaited()
