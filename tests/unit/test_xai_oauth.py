"""Unit coverage for the xAI (Grok) device OAuth client.

Focus: deterministic fake-HTTP behavior of the RFC 8628 device flow on
auth.x.ai -- device code request, pending/slow_down/denied/expired poll
handling, refresh with refresh-token preservation, expiry computation, the
egress opt-in guard, fixed credential-safe error messages, and claims
extraction that never echoes the token.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import parse_qs

import aiohttp
import pytest

import app.core.clients.xai_oauth as xai_oauth_module
from app.core.clients.codex import CodexTransportError
from app.core.clients.xai_oauth import (
    XAI_DEVICE_CODE_PATH,
    XAI_DEVICE_GRANT_TYPE,
    XAI_OAUTH_CLIENT_ID,
    XAI_OAUTH_SCOPE,
    XAI_TOKEN_PATH,
    XAI_TRANSPORT_ERROR_MESSAGE,
    XaiDevicePending,
    XaiOAuthError,
    XaiTokens,
    extract_xai_account_claims,
    next_poll_interval,
    poll_xai_device_token,
    refresh_xai_tokens,
    request_xai_device_code,
)
from app.core.upstream_proxy import ResolvedProxyEndpoint, ResolvedUpstreamRoute

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
CLAIMS_EXP = int(datetime(2026, 1, 1, 4, 0, 0, tzinfo=timezone.utc).timestamp())
ROUTE = ResolvedUpstreamRoute(
    mode="account_bound",
    pool_id="pool_xai",
    endpoint=ResolvedProxyEndpoint("ep_xai", "socks5", "proxy.test", 1080),
)


class _FakeResponse:
    def __init__(self, *, status: int, data: Any) -> None:
        self.status = status
        self._data = data

    async def json(self, content_type: str | None = None) -> Any:
        del content_type
        return self._data

    async def text(self) -> str:
        return json.dumps(self._data)

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        del exc_type, exc, tb
        return False


class _FakeSession:
    def __init__(self, *, response: _FakeResponse | None = None, error: BaseException | None = None) -> None:
        self._response = response
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"url": url, **kwargs})
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response


class _SessionLease:
    def __init__(self, session: _FakeSession) -> None:
        self._session = session
        self.released = 0

    def __call__(self, _session: Any = None) -> _SessionLease:
        return self

    async def __aenter__(self) -> _FakeSession:
        return self._session

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        del exc_type, exc, tb
        self.released += 1
        return False


class _FakeCodexClient:
    def __init__(self, *, response: Any = None, error: BaseException | None = None) -> None:
        self._response = response
        self._error = error
        self.calls: list[dict[str, Any]] = []
        self.closed = 0

    async def request(self, method: str, url: str, *, route: Any, **kwargs: Any) -> Any:
        del route
        self.calls.append({"method": method, "url": url, **kwargs})
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response

    async def close(self) -> None:
        self.closed += 1


def _install_session(monkeypatch: pytest.MonkeyPatch, session: _FakeSession) -> _SessionLease:
    lease = _SessionLease(session)
    monkeypatch.setattr(xai_oauth_module, "lease_http_session", lease)
    return lease


def _codex_response(status: int, data: Any) -> Any:
    return SimpleNamespace(status_code=status, json=lambda: data)


def _form_body(call: dict[str, Any]) -> dict[str, list[str]]:
    return parse_qs(call["data"])


def _jwt(payload: dict[str, Any]) -> str:
    body = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"header.{body}.signature"


def _device_code_response(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "device_code": "device-code-1",
        "user_code": "ABCD-EFGH",
        "verification_uri": "https://accounts.x.ai/device",
        "verification_uri_complete": "https://accounts.x.ai/device?code=ABCD-EFGH",
        "expires_in": 600,
        "interval": 5,
    }
    data.update(overrides)
    return data


# -- egress guard -------------------------------------------------------------


async def test_device_code_requires_route_or_direct_egress_opt_in() -> None:
    # The guard raises before any network I/O, so no session is even needed.
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await request_xai_device_code()
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await poll_xai_device_token(device_code="d")
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await refresh_xai_tokens(refresh_token="r")


async def test_poll_and_refresh_allow_direct_egress_when_opted_in(monkeypatch: pytest.MonkeyPatch) -> None:
    pending_session = _FakeSession(response=_FakeResponse(status=400, data={"error": "authorization_pending"}))
    token_session = _FakeSession(response=_FakeResponse(status=200, data={"access_token": "at"}))
    pending_lease = _install_session(monkeypatch, pending_session)
    result = await poll_xai_device_token(device_code="d", allow_direct_egress=True)
    assert isinstance(result, XaiDevicePending)
    assert result.slow_down is False
    assert pending_lease.released == 1
    _install_session(monkeypatch, token_session)
    tokens = await refresh_xai_tokens(refresh_token="r", allow_direct_egress=True)
    assert tokens.access_token == "at"


# -- device code request ------------------------------------------------------


async def test_device_code_request_posts_client_id_and_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_device_code_response()))
    _install_session(monkeypatch, session)

    device_code = await request_xai_device_code(allow_direct_egress=True)

    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["url"] == f"https://auth.x.ai{XAI_DEVICE_CODE_PATH}"
    body = _form_body(call)
    assert body["client_id"] == [XAI_OAUTH_CLIENT_ID]
    assert body["scope"] == [XAI_OAUTH_SCOPE]
    assert device_code.device_code == "device-code-1"
    assert device_code.user_code == "ABCD-EFGH"
    assert device_code.verification_url == "https://accounts.x.ai/device"
    assert device_code.verification_url_complete == "https://accounts.x.ai/device?code=ABCD-EFGH"
    assert device_code.interval_seconds == 5
    assert device_code.expires_in_seconds == 600


async def test_device_code_request_applies_rfc_defaults_when_fields_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(
            status=200,
            data={"device_code": "d", "user_code": "u", "verification_uri": "https://accounts.x.ai/device"},
        )
    )
    _install_session(monkeypatch, session)

    device_code = await request_xai_device_code(allow_direct_egress=True)

    assert device_code.interval_seconds == 5
    assert device_code.expires_in_seconds == 600
    assert device_code.verification_url_complete is None


async def test_device_code_request_accepts_base_url_and_scope_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_device_code_response()))
    _install_session(monkeypatch, session)

    device_code = await request_xai_device_code(
        base_url="https://auth.example.com/",
        client_id="custom-client",
        scope="openid profile",
        allow_direct_egress=True,
    )

    assert session.calls[0]["url"] == "https://auth.example.com/oauth2/device/code"
    assert _form_body(session.calls[0])["scope"] == ["openid profile"]
    assert device_code.device_code == "device-code-1"


async def test_device_code_request_rejects_missing_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"device_code": "d", "user_code": "u"}))
    _install_session(monkeypatch, session)

    with pytest.raises(XaiOAuthError) as exc_info:
        await request_xai_device_code(allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == "xAI auth response missing fields"


# -- poll handling ------------------------------------------------------------


async def test_poll_posts_device_grant_form(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=200, data={"access_token": "at", "refresh_token": "rt", "expires_in": 3600})
    )
    _install_session(monkeypatch, session)

    result = await poll_xai_device_token(device_code="device-code-1", allow_direct_egress=True, now=NOW)

    call = session.calls[0]
    assert call["url"] == f"https://auth.x.ai{XAI_TOKEN_PATH}"
    body = _form_body(call)
    assert body["grant_type"] == [XAI_DEVICE_GRANT_TYPE]
    assert body["device_code"] == ["device-code-1"]
    assert body["client_id"] == [XAI_OAUTH_CLIENT_ID]
    assert isinstance(result, XaiTokens)
    assert result.access_token == "at"
    assert result.refresh_token == "rt"
    assert result.expires_at == NOW.replace(tzinfo=None) + timedelta(seconds=3600)
    assert result.expires_at is not None and result.expires_at.tzinfo is None


@pytest.mark.parametrize(
    ("error", "expected_slow_down"),
    [("authorization_pending", False), ("slow_down", True)],
)
async def test_poll_maps_pending_and_slow_down(
    monkeypatch: pytest.MonkeyPatch, error: str, expected_slow_down: bool
) -> None:
    session = _FakeSession(response=_FakeResponse(status=400, data={"error": error}))
    _install_session(monkeypatch, session)

    pending = await poll_xai_device_token(device_code="d", allow_direct_egress=True)

    assert isinstance(pending, XaiDevicePending)
    assert pending.slow_down is expected_slow_down


@pytest.mark.parametrize(
    ("error", "expected_message"),
    [("access_denied", "xAI authorization was denied"), ("expired_token", "xAI device code expired")],
)
async def test_poll_stops_on_denied_and_expired(
    monkeypatch: pytest.MonkeyPatch, error: str, expected_message: str
) -> None:
    session = _FakeSession(response=_FakeResponse(status=400, data={"error": error}))
    _install_session(monkeypatch, session)

    with pytest.raises(XaiOAuthError) as exc_info:
        await poll_xai_device_token(device_code="d", allow_direct_egress=True)
    assert exc_info.value.code == error
    assert exc_info.value.message == expected_message
    assert exc_info.value.status_code == 400


async def test_poll_does_not_echo_server_error_description(monkeypatch: pytest.MonkeyPatch) -> None:
    leaked = "token=sk-secret-value"
    session = _FakeSession(
        response=_FakeResponse(status=400, data={"error": "access_denied", "error_description": leaked})
    )
    _install_session(monkeypatch, session)

    with pytest.raises(XaiOAuthError) as exc_info:
        await poll_xai_device_token(device_code="d", allow_direct_egress=True)
    assert exc_info.value.message == "xAI authorization was denied"
    assert leaked not in str(exc_info.value)


async def test_poll_maps_unknown_error_to_status_code(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=418, data={"error": "some_future_error"}))
    _install_session(monkeypatch, session)

    with pytest.raises(XaiOAuthError) as exc_info:
        await poll_xai_device_token(device_code="d", allow_direct_egress=True)
    assert exc_info.value.code == "http_418"
    assert exc_info.value.message == "xAI auth request failed"


async def test_poll_rejects_success_response_without_access_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"token_type": "Bearer"}))
    _install_session(monkeypatch, session)

    with pytest.raises(XaiOAuthError) as exc_info:
        await poll_xai_device_token(device_code="d", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == "xAI auth response missing tokens"


# -- refresh handling ---------------------------------------------------------


async def test_refresh_returns_rotated_refresh_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=200, data={"access_token": "at2", "refresh_token": "rt2", "expires_in": 7200})
    )
    _install_session(monkeypatch, session)

    tokens = await refresh_xai_tokens(refresh_token="rt1", allow_direct_egress=True, now=NOW)

    assert _form_body(session.calls[0])["refresh_token"] == ["rt1"]
    assert tokens.access_token == "at2"
    assert tokens.refresh_token == "rt2"
    assert tokens.expires_at == NOW.replace(tzinfo=None) + timedelta(seconds=7200)


async def test_refresh_preserves_refresh_token_when_omitted(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"access_token": "at2", "expires_in": 3600}))
    _install_session(monkeypatch, session)

    tokens = await refresh_xai_tokens(refresh_token="rt1", allow_direct_egress=True)

    assert tokens.refresh_token == "rt1"


async def test_refresh_rejects_invalid_grant_with_fixed_message(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=400, data={"error": "invalid_grant"}))
    _install_session(monkeypatch, session)

    with pytest.raises(XaiOAuthError) as exc_info:
        await refresh_xai_tokens(refresh_token="rt1", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_grant"
    assert exc_info.value.message == "xAI refresh token was rejected"


@pytest.mark.parametrize("status", [307, 503])
async def test_refresh_rejects_non_success_even_with_tokens(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    data = {"access_token": "fixture", "expires_in": 3600}
    session = _FakeSession(response=_FakeResponse(status=status, data=data))
    _install_session(monkeypatch, session)
    with pytest.raises(XaiOAuthError) as direct:
        await refresh_xai_tokens(refresh_token="test", allow_direct_egress=True)
    assert direct.value.status_code == status and session.calls[0]["allow_redirects"] is False
    client = _FakeCodexClient(response=_codex_response(status, data))
    with pytest.raises(XaiOAuthError) as routed:
        await refresh_xai_tokens(refresh_token="test", route=ROUTE, codex_client=cast(Any, client))
    assert routed.value.status_code == status and client.calls[0]["allow_redirects"] is False


@pytest.mark.parametrize(
    "data",
    [
        {"access_token": " "},
        {"access_token": "test", "refresh_token": " "},
        {"access_token": "test", "expires_in": 10**30},
    ],
)
async def test_refresh_refuses_unusable_credentials(monkeypatch: pytest.MonkeyPatch, data: dict[str, Any]) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=data))
    _install_session(monkeypatch, session)
    with pytest.raises(XaiOAuthError) as exc_info:
        await refresh_xai_tokens(refresh_token="test", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"


async def test_refresh_requires_a_refresh_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"access_token": "at"}))
    _install_session(monkeypatch, session)

    with pytest.raises(XaiOAuthError) as exc_info:
        await refresh_xai_tokens(refresh_token="", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_request"
    assert session.calls == []


# -- transport failures -------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        aiohttp.ClientError("https://proxy:secret@host failed"),
        asyncio.TimeoutError(),
    ],
)
async def test_transport_failures_map_to_fixed_message(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    session = _FakeSession(error=error)
    _install_session(monkeypatch, session)

    with pytest.raises(XaiOAuthError) as exc_info:
        await request_xai_device_code(allow_direct_egress=True)
    assert exc_info.value.code == "transport_error"
    assert exc_info.value.message == XAI_TRANSPORT_ERROR_MESSAGE
    assert "secret" not in str(exc_info.value)
    assert "auth.x.ai" not in str(exc_info.value)


async def test_transport_failures_are_logged_without_secrets(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    session = _FakeSession(error=aiohttp.ClientError("socks5://user:pass@gateway:1080 failed"))
    _install_session(monkeypatch, session)

    with pytest.raises(XaiOAuthError):
        await request_xai_device_code(allow_direct_egress=True)

    assert "socks5://user:pass@gateway:1080" not in caplog.text
    assert "ClientError" in caplog.text


# -- routed path --------------------------------------------------------------


async def test_device_code_request_via_route() -> None:
    client = _FakeCodexClient(response=_codex_response(200, _device_code_response()))

    device_code = await request_xai_device_code(route=ROUTE, codex_client=cast(Any, client))

    assert len(client.calls) == 1
    assert client.calls[0]["method"] == "POST"
    assert client.calls[0]["url"] == f"https://auth.x.ai{XAI_DEVICE_CODE_PATH}"
    assert _form_body(client.calls[0])["client_id"] == [XAI_OAUTH_CLIENT_ID]
    assert client.closed == 0
    assert device_code.user_code == "ABCD-EFGH"


async def test_poll_via_route_maps_pending_from_codex_response() -> None:
    client = _FakeCodexClient(response=_codex_response(400, {"error": "authorization_pending"}))

    pending = await poll_xai_device_token(device_code="d", route=ROUTE, codex_client=cast(Any, client))

    assert isinstance(pending, XaiDevicePending)
    assert pending.slow_down is False


async def test_route_transport_error_maps_to_fixed_message() -> None:
    client = _FakeCodexClient(error=CodexTransportError("proxy credential leak"))

    with pytest.raises(XaiOAuthError) as exc_info:
        await refresh_xai_tokens(refresh_token="rt", route=ROUTE, codex_client=cast(Any, client))
    assert exc_info.value.code == "transport_error"
    assert exc_info.value.message == XAI_TRANSPORT_ERROR_MESSAGE
    assert "leak" not in str(exc_info.value)


async def test_route_client_is_owned_and_closed_when_not_injected(monkeypatch: pytest.MonkeyPatch) -> None:
    constructed: list[_FakeCodexClient] = []

    def _owned_factory(_session: object) -> _FakeCodexClient:
        client = _FakeCodexClient(response=_codex_response(200, _device_code_response()))
        constructed.append(client)
        return client

    monkeypatch.setattr(xai_oauth_module, "CodexClient", _owned_factory)
    monkeypatch.setattr(xai_oauth_module, "create_codex_session", lambda: object())

    device_code = await request_xai_device_code(route=ROUTE)

    assert device_code.device_code == "device-code-1"
    assert constructed[0].closed == 1


# -- helpers ------------------------------------------------------------------


def test_next_poll_interval_widens_per_slow_down() -> None:
    assert next_poll_interval(5) == 5
    assert next_poll_interval(5, 1) == 10
    assert next_poll_interval(5, 3) == 20
    assert next_poll_interval(5, -2) == 5


def test_extract_xai_account_claims_parses_jwt_payload() -> None:
    token = _jwt({"sub": "user-123", "email": "dev@example.com", "name": "Dev", "exp": CLAIMS_EXP})

    claims = extract_xai_account_claims(token)

    assert claims.subject == "user-123"
    assert claims.email == "dev@example.com"
    assert claims.name == "Dev"
    assert claims.expires_at == datetime(2026, 1, 1, 4, 0, 0)
    assert claims.expires_at is not None and claims.expires_at.tzinfo is None


def test_extract_xai_account_claims_accepts_string_exp() -> None:
    claims = extract_xai_account_claims(_jwt({"sub": "user-123", "exp": str(CLAIMS_EXP)}))
    assert claims.expires_at == datetime(2026, 1, 1, 4, 0, 0)


@pytest.mark.parametrize(
    "token",
    ["", "not-a-jwt", "header.only", "[]", "a.@@invalid@@.c", '{"sub": "user-123"}', _jwt({"sub": 42, "exp": True})],
)
def test_extract_xai_account_claims_is_total(token: str) -> None:
    claims = extract_xai_account_claims(token)
    assert claims.subject is None
    assert claims.email is None
    assert claims.name is None
    assert claims.expires_at is None


def test_extract_xai_account_claims_never_returns_the_token() -> None:
    token = _jwt({"sub": "user-123", "email": "dev@example.com"})

    claims = extract_xai_account_claims(token)

    assert claims.subject == "user-123"
    assert claims.email == "dev@example.com"
    assert all(field != token for field in (claims.subject, claims.email, claims.name, claims.expires_at))
