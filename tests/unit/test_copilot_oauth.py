"""Unit coverage for the GitHub Copilot auth client.

Focus: deterministic fake-HTTP behavior of the two-stage flow -- the RFC 8628
device flow on github.com (device code request, pending/slow_down/denied/
expired poll handling, durable ``ghu_`` token model) and the Copilot session
exchange at ``api.github.com/copilot_internal/v2/token`` (editor headers,
epoch expiry, refresh hint, ``endpoints.api``). Also covers the egress opt-in
guard, bounded response reads, fixed credential-safe error messages, and the
fact that neither server error text nor tokens ever reach messages or logs.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import parse_qs

import aiohttp
import pytest

import app.core.clients.copilot_oauth as copilot_oauth_module
from app.core.clients.codex import CodexTransportError
from app.core.clients.copilot_oauth import (
    COPILOT_DEVICE_DEFAULT_EXPIRES_IN_SECONDS,
    COPILOT_DEVICE_DEFAULT_INTERVAL_SECONDS,
    COPILOT_EXCHANGE_EDITOR_HEADERS,
    COPILOT_MAX_RESPONSE_BYTES,
    COPILOT_OAUTH_CLIENT_ID,
    COPILOT_OAUTH_SCOPE,
    COPILOT_RESPONSE_TOO_LARGE_MESSAGE,
    COPILOT_TOKEN_EXCHANGE_PATH,
    COPILOT_TRANSPORT_ERROR_MESSAGE,
    GITHUB_ACCESS_TOKEN_PATH,
    GITHUB_DEVICE_CODE_PATH,
    GITHUB_DEVICE_GRANT_TYPE,
    CopilotDevicePending,
    CopilotOAuthError,
    CopilotSessionToken,
    GitHubTokens,
    exchange_copilot_session_token,
    next_poll_interval,
    poll_github_device_token,
    request_github_device_code,
)
from app.core.upstream_proxy import ResolvedProxyEndpoint, ResolvedUpstreamRoute

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
SESSION_EXPIRES_AT = int(datetime(2026, 1, 1, 12, 30, 0, tzinfo=timezone.utc).timestamp())
SECRET_GITHUB_TOKEN = "ghu_unit_test_secret_token_value"
SECRET_SESSION_TOKEN = "tid=unit-test-secret-session-token"
ROUTE = ResolvedUpstreamRoute(
    mode="account_bound",
    pool_id="pool_copilot",
    endpoint=ResolvedProxyEndpoint("ep_copilot", "socks5", "proxy.test", 1080),
)


class _FakeResponse:
    def __init__(self, *, status: int, data: Any = None, body: bytes | None = None) -> None:
        self.status = status
        self._data = data
        if isinstance(body, bytes):
            self.content = body
        elif data is not None:
            self.content = json.dumps(data).encode("utf-8")
        else:
            self.content = b""

    async def read(self) -> bytes:
        return self.content

    async def json(self, content_type: str | None = None) -> Any:
        del content_type
        return self._data

    async def text(self) -> str:
        return self.content.decode("utf-8")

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
        self.calls.append({"method": "POST", "url": url, **kwargs})
        return self._request()

    def get(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"method": "GET", "url": url, **kwargs})
        return self._request()

    def _request(self) -> _FakeResponse:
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
    monkeypatch.setattr(copilot_oauth_module, "lease_http_session", lease)
    return lease


def _codex_response(status: int, data: Any) -> Any:
    return SimpleNamespace(status_code=status, json=lambda: data)


def _form_body(call: dict[str, Any]) -> dict[str, list[str]]:
    return parse_qs(call["data"])


def _device_code_response(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "device_code": "device-code-1",
        "user_code": "ABCD-EFGH",
        "verification_uri": "https://github.com/login/device",
        "verification_uri_complete": "https://github.com/login/device?user_code=ABCD-EFGH",
        "expires_in": 900,
        "interval": 5,
    }
    data.update(overrides)
    return data


def _session_token_response(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "token": SECRET_SESSION_TOKEN,
        "expires_at": SESSION_EXPIRES_AT,
        "refresh_in": 1200,
        "endpoints": {"api": "https://api.githubcopilot.com", "origin": "https://api.githubcopilot.com"},
        "sku": "individual",
        "individual": True,
    }
    data.update(overrides)
    return data


# -- egress guard -------------------------------------------------------------


async def test_every_exchange_requires_route_or_direct_egress_opt_in() -> None:
    # The guard raises before any network I/O, so no session is even needed.
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await request_github_device_code()
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await poll_github_device_token(device_code="d")
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await exchange_copilot_session_token(github_token=SECRET_GITHUB_TOKEN)


async def test_exchanges_allow_direct_egress_when_opted_in(monkeypatch: pytest.MonkeyPatch) -> None:
    pending_session = _FakeSession(response=_FakeResponse(status=400, data={"error": "authorization_pending"}))
    tokens_session = _FakeSession(response=_FakeResponse(status=200, data={"access_token": SECRET_GITHUB_TOKEN}))
    exchange_session = _FakeSession(response=_FakeResponse(status=200, data=_session_token_response()))
    pending_lease = _install_session(monkeypatch, pending_session)
    pending = await poll_github_device_token(device_code="d", allow_direct_egress=True)
    assert isinstance(pending, CopilotDevicePending)
    assert pending_lease.released == 1
    _install_session(monkeypatch, tokens_session)
    tokens = await poll_github_device_token(device_code="d", allow_direct_egress=True, now=NOW)
    assert isinstance(tokens, GitHubTokens)
    _install_session(monkeypatch, exchange_session)
    session_token = await exchange_copilot_session_token(github_token=SECRET_GITHUB_TOKEN, allow_direct_egress=True)
    assert isinstance(session_token, CopilotSessionToken)


# -- device code request ------------------------------------------------------


async def test_device_code_request_posts_client_id_and_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_device_code_response()))
    _install_session(monkeypatch, session)

    device_code = await request_github_device_code(allow_direct_egress=True)

    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["url"] == f"https://github.com{GITHUB_DEVICE_CODE_PATH}"
    assert call["headers"]["Accept"] == "application/json"
    body = _form_body(call)
    assert body["client_id"] == [COPILOT_OAUTH_CLIENT_ID]
    assert body["scope"] == [COPILOT_OAUTH_SCOPE]
    assert device_code.device_code == "device-code-1"
    assert device_code.user_code == "ABCD-EFGH"
    assert device_code.verification_url == "https://github.com/login/device"
    assert device_code.verification_url_complete == "https://github.com/login/device?user_code=ABCD-EFGH"
    assert device_code.interval_seconds == 5
    assert device_code.expires_in_seconds == 900


async def test_device_code_request_applies_rfc_defaults_when_fields_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(
            status=200,
            data={"device_code": "d", "user_code": "u", "verification_uri": "https://github.com/login/device"},
        )
    )
    _install_session(monkeypatch, session)

    device_code = await request_github_device_code(allow_direct_egress=True)

    assert device_code.interval_seconds == COPILOT_DEVICE_DEFAULT_INTERVAL_SECONDS
    assert device_code.expires_in_seconds == COPILOT_DEVICE_DEFAULT_EXPIRES_IN_SECONDS
    assert device_code.verification_url_complete is None


async def test_device_code_request_accepts_base_url_and_scope_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_device_code_response()))
    _install_session(monkeypatch, session)

    device_code = await request_github_device_code(
        base_url="https://github.example.com/",
        client_id="custom-client",
        scope="read:user repo",
        allow_direct_egress=True,
    )

    assert session.calls[0]["url"] == "https://github.example.com/login/device/code"
    assert _form_body(session.calls[0])["client_id"] == ["custom-client"]
    assert _form_body(session.calls[0])["scope"] == ["read:user repo"]
    assert device_code.device_code == "device-code-1"


async def test_device_code_request_rejects_missing_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"device_code": "d", "user_code": "u"}))
    _install_session(monkeypatch, session)

    with pytest.raises(CopilotOAuthError) as exc_info:
        await request_github_device_code(allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == "Copilot auth response missing fields"


# -- poll handling ------------------------------------------------------------


async def test_poll_posts_device_grant_form(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(
            status=200,
            data={"access_token": SECRET_GITHUB_TOKEN, "token_type": "bearer", "scope": "read:user"},
        )
    )
    _install_session(monkeypatch, session)

    result = await poll_github_device_token(device_code="device-code-1", allow_direct_egress=True, now=NOW)

    call = session.calls[0]
    assert call["url"] == f"https://github.com{GITHUB_ACCESS_TOKEN_PATH}"
    assert call["headers"]["Accept"] == "application/json"
    body = _form_body(call)
    assert body["grant_type"] == [GITHUB_DEVICE_GRANT_TYPE]
    assert body["device_code"] == ["device-code-1"]
    assert body["client_id"] == [COPILOT_OAUTH_CLIENT_ID]
    assert isinstance(result, GitHubTokens)
    assert result.github_token == SECRET_GITHUB_TOKEN
    assert result.token_type == "bearer"
    assert result.scope == "read:user"


async def test_poll_mints_a_durable_token_without_refresh_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"access_token": SECRET_GITHUB_TOKEN}))
    _install_session(monkeypatch, session)

    tokens = await poll_github_device_token(device_code="d", allow_direct_egress=True, now=NOW)

    assert isinstance(tokens, GitHubTokens)
    # GitHub's durable ghu token carries no refresh token or server lifetime
    # today; the fields stay None until a future behavior populates them.
    assert tokens.refresh_token is None
    assert tokens.expires_at is None


async def test_poll_computes_expires_at_when_the_server_reports_one(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"access_token": "at", "expires_in": 3600}))
    _install_session(monkeypatch, session)

    tokens = await poll_github_device_token(device_code="d", allow_direct_egress=True, now=NOW)

    assert isinstance(tokens, GitHubTokens)
    assert tokens.expires_at == NOW.replace(tzinfo=None) + timedelta(seconds=3600)
    assert tokens.expires_at is not None and tokens.expires_at.tzinfo is None


@pytest.mark.parametrize(
    ("error", "expected_slow_down"),
    [("authorization_pending", False), ("slow_down", True)],
)
async def test_poll_maps_pending_and_slow_down(
    monkeypatch: pytest.MonkeyPatch, error: str, expected_slow_down: bool
) -> None:
    # GitHub reports these error codes in the body even alongside HTTP 200.
    session = _FakeSession(response=_FakeResponse(status=200, data={"error": error}))
    _install_session(monkeypatch, session)

    pending = await poll_github_device_token(device_code="d", allow_direct_egress=True)

    assert isinstance(pending, CopilotDevicePending)
    assert pending.slow_down is expected_slow_down


@pytest.mark.parametrize(
    ("error", "expected_message"),
    [("access_denied", "GitHub authorization was denied"), ("expired_token", "GitHub device code expired")],
)
@pytest.mark.parametrize("status", [200, 400])
async def test_poll_stops_on_denied_and_expired(
    monkeypatch: pytest.MonkeyPatch, error: str, expected_message: str, status: int
) -> None:
    session = _FakeSession(response=_FakeResponse(status=status, data={"error": error}))
    _install_session(monkeypatch, session)

    with pytest.raises(CopilotOAuthError) as exc_info:
        await poll_github_device_token(device_code="d", allow_direct_egress=True)
    assert exc_info.value.code == error
    assert exc_info.value.message == expected_message
    assert exc_info.value.status_code == status


async def test_poll_does_not_echo_server_error_description(monkeypatch: pytest.MonkeyPatch) -> None:
    leaked = "token=ghu-secret-value"
    session = _FakeSession(
        response=_FakeResponse(status=400, data={"error": "access_denied", "error_description": leaked})
    )
    _install_session(monkeypatch, session)

    with pytest.raises(CopilotOAuthError) as exc_info:
        await poll_github_device_token(device_code="d", allow_direct_egress=True)
    assert exc_info.value.message == "GitHub authorization was denied"
    assert leaked not in str(exc_info.value)


async def test_poll_maps_unknown_error_to_status_code(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=418, data={"error": "some_future_error"}))
    _install_session(monkeypatch, session)

    with pytest.raises(CopilotOAuthError) as exc_info:
        await poll_github_device_token(device_code="d", allow_direct_egress=True)
    assert exc_info.value.code == "http_418"
    assert exc_info.value.message == "GitHub auth request failed"


async def test_poll_rejects_success_response_without_access_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"token_type": "bearer"}))
    _install_session(monkeypatch, session)

    with pytest.raises(CopilotOAuthError) as exc_info:
        await poll_github_device_token(device_code="d", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == "Copilot auth response missing tokens"


# -- Copilot session exchange -------------------------------------------------


async def test_exchange_requires_a_github_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_session_token_response()))
    _install_session(monkeypatch, session)

    with pytest.raises(CopilotOAuthError) as exc_info:
        await exchange_copilot_session_token(github_token="", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_request"
    assert session.calls == []


async def test_exchange_gets_with_bearer_and_editor_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_session_token_response()))
    _install_session(monkeypatch, session)

    session_token = await exchange_copilot_session_token(github_token=SECRET_GITHUB_TOKEN, allow_direct_egress=True)

    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == f"https://api.github.com{COPILOT_TOKEN_EXCHANGE_PATH}"
    assert call["headers"]["Authorization"] == f"Bearer {SECRET_GITHUB_TOKEN}"
    assert call["headers"]["Accept"] == "application/json"
    for name, value in COPILOT_EXCHANGE_EDITOR_HEADERS.items():
        assert call["headers"][name] == value
    assert "data" not in call
    assert session_token.token == SECRET_SESSION_TOKEN


async def test_exchange_parses_epoch_expiry_refresh_hint_and_api_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_session_token_response()))
    _install_session(monkeypatch, session)

    session_token = await exchange_copilot_session_token(
        github_token=SECRET_GITHUB_TOKEN, allow_direct_egress=True, now=NOW
    )

    assert session_token.expires_at == datetime(2026, 1, 1, 12, 30, 0)
    assert session_token.expires_at.tzinfo is None
    assert session_token.refresh_in_seconds == 1200
    assert session_token.api_endpoint == "https://api.githubcopilot.com"


async def test_exchange_treats_refresh_in_as_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    data = _session_token_response()
    del data["refresh_in"]
    session = _FakeSession(response=_FakeResponse(status=200, data=data))
    _install_session(monkeypatch, session)

    session_token = await exchange_copilot_session_token(github_token=SECRET_GITHUB_TOKEN, allow_direct_egress=True)

    assert session_token.refresh_in_seconds is None


@pytest.mark.parametrize(
    ("overrides", "expected_message"),
    [
        # Wrong field types fail as invalid responses...
        ({"token": 123}, "Copilot session response invalid"),
        ({"endpoints": "https://api.githubcopilot.com"}, "Copilot session response invalid"),
        ({"expires_at": "not-a-number"}, "Copilot session response invalid"),
        # ...absent or empty required fields fail as missing fields...
        ({"token": ""}, "Copilot session response missing fields"),
        ({"endpoints": {}}, "Copilot session response missing fields"),
        # ...and a missing or zero expiry fails as missing expiry.
        ({"expires_at": 0}, "Copilot session response missing expiry"),
    ],
)
async def test_exchange_rejects_incomplete_sessions(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, Any], expected_message: str
) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_session_token_response(**overrides)))
    _install_session(monkeypatch, session)

    with pytest.raises(CopilotOAuthError) as exc_info:
        await exchange_copilot_session_token(github_token=SECRET_GITHUB_TOKEN, allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == expected_message


async def test_exchange_rejects_oversized_response_body(monkeypatch: pytest.MonkeyPatch) -> None:
    oversized = b'{"token": "' + b"a" * (COPILOT_MAX_RESPONSE_BYTES + 16) + b'"}'
    session = _FakeSession(response=_FakeResponse(status=200, body=oversized))
    _install_session(monkeypatch, session)

    with pytest.raises(CopilotOAuthError) as exc_info:
        await exchange_copilot_session_token(github_token=SECRET_GITHUB_TOKEN, allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == COPILOT_RESPONSE_TOO_LARGE_MESSAGE
    assert "aaaa" not in str(exc_info.value)


async def test_exchange_maps_error_status_without_echoing_github_message(monkeypatch: pytest.MonkeyPatch) -> None:
    # GitHub API error bodies carry free-text "message" fields; none of it may
    # surface through the fixed credential-safe error.
    session = _FakeSession(response=_FakeResponse(status=401, data={"message": "Bad credentials"}))
    _install_session(monkeypatch, session)

    with pytest.raises(CopilotOAuthError) as exc_info:
        await exchange_copilot_session_token(github_token=SECRET_GITHUB_TOKEN, allow_direct_egress=True)
    assert exc_info.value.code == "http_401"
    assert exc_info.value.message == "GitHub auth request failed"
    assert "Bad credentials" not in str(exc_info.value)


async def test_exchange_maps_allowlisted_error_code(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=401, data={"error": "bad_credentials"}))
    _install_session(monkeypatch, session)

    with pytest.raises(CopilotOAuthError) as exc_info:
        await exchange_copilot_session_token(github_token=SECRET_GITHUB_TOKEN, allow_direct_egress=True)
    assert exc_info.value.code == "bad_credentials"
    assert exc_info.value.message == "GitHub token was rejected"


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

    with pytest.raises(CopilotOAuthError) as exc_info:
        await request_github_device_code(allow_direct_egress=True)
    assert exc_info.value.code == "transport_error"
    assert exc_info.value.message == COPILOT_TRANSPORT_ERROR_MESSAGE
    assert "secret" not in str(exc_info.value)
    assert "github.com" not in str(exc_info.value)


async def test_transport_failures_are_logged_without_secrets(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    session = _FakeSession(error=aiohttp.ClientError("socks5://user:pass@gateway:1080 failed"))
    _install_session(monkeypatch, session)

    with pytest.raises(CopilotOAuthError):
        await request_github_device_code(allow_direct_egress=True)

    assert "socks5://user:pass@gateway:1080" not in caplog.text
    assert "ClientError" in caplog.text


async def test_exchange_transport_failure_never_leaks_the_bearer_token(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    session = _FakeSession(error=aiohttp.ClientError("proxy tunnel to api.github.com failed"))
    _install_session(monkeypatch, session)

    with pytest.raises(CopilotOAuthError) as exc_info:
        await exchange_copilot_session_token(github_token=SECRET_GITHUB_TOKEN, allow_direct_egress=True)
    assert exc_info.value.code == "transport_error"
    assert SECRET_GITHUB_TOKEN not in str(exc_info.value)
    assert SECRET_GITHUB_TOKEN not in caplog.text


# -- routed path --------------------------------------------------------------


async def test_device_code_request_via_route() -> None:
    client = _FakeCodexClient(response=_codex_response(200, _device_code_response()))

    device_code = await request_github_device_code(route=ROUTE, codex_client=cast(Any, client))

    assert len(client.calls) == 1
    assert client.calls[0]["method"] == "POST"
    assert client.calls[0]["url"] == f"https://github.com{GITHUB_DEVICE_CODE_PATH}"
    assert _form_body(client.calls[0])["client_id"] == [COPILOT_OAUTH_CLIENT_ID]
    assert client.closed == 0
    assert device_code.user_code == "ABCD-EFGH"


async def test_poll_via_route_maps_pending_from_codex_response() -> None:
    client = _FakeCodexClient(response=_codex_response(200, {"error": "slow_down"}))

    pending = await poll_github_device_token(device_code="d", route=ROUTE, codex_client=cast(Any, client))

    assert isinstance(pending, CopilotDevicePending)
    assert pending.slow_down is True


async def test_exchange_via_route_uses_get_and_carries_editor_headers() -> None:
    client = _FakeCodexClient(response=_codex_response(200, _session_token_response()))

    session_token = await exchange_copilot_session_token(
        github_token=SECRET_GITHUB_TOKEN, route=ROUTE, codex_client=cast(Any, client)
    )

    call = client.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == f"https://api.github.com{COPILOT_TOKEN_EXCHANGE_PATH}"
    assert call["headers"]["Authorization"] == f"Bearer {SECRET_GITHUB_TOKEN}"
    assert call["headers"]["Editor-Version"] == COPILOT_EXCHANGE_EDITOR_HEADERS["Editor-Version"]
    assert "data" not in call
    assert client.closed == 0
    assert session_token.api_endpoint == "https://api.githubcopilot.com"


async def test_route_transport_error_maps_to_fixed_message() -> None:
    client = _FakeCodexClient(error=CodexTransportError("proxy credential leak"))

    with pytest.raises(CopilotOAuthError) as exc_info:
        await poll_github_device_token(device_code="d", route=ROUTE, codex_client=cast(Any, client))
    assert exc_info.value.code == "transport_error"
    assert exc_info.value.message == COPILOT_TRANSPORT_ERROR_MESSAGE
    assert "leak" not in str(exc_info.value)


@pytest.mark.parametrize(
    ("call", "kwargs"),
    [
        (request_github_device_code, {}),
        (poll_github_device_token, {"device_code": "d"}),
        (exchange_copilot_session_token, {"github_token": SECRET_GITHUB_TOKEN}),
    ],
)
async def test_route_client_is_owned_and_closed_when_not_injected(
    monkeypatch: pytest.MonkeyPatch,
    call: Any,
    kwargs: dict[str, Any],
) -> None:
    constructed: list[_FakeCodexClient] = []

    def _owned_factory(_session: object) -> _FakeCodexClient:
        client = _FakeCodexClient(
            response=_codex_response(
                200,
                _device_code_response()
                if call is request_github_device_code
                else _session_token_response()
                if call is exchange_copilot_session_token
                else {"access_token": "at"},
            )
        )
        constructed.append(client)
        return client

    monkeypatch.setattr(copilot_oauth_module, "CodexClient", _owned_factory)
    monkeypatch.setattr(copilot_oauth_module, "create_codex_session", lambda: object())

    await call(route=ROUTE, **kwargs)

    assert constructed[0].closed == 1


# -- helpers ------------------------------------------------------------------


def test_next_poll_interval_widens_per_slow_down() -> None:
    assert next_poll_interval(5) == 5
    assert next_poll_interval(5, 1) == 10
    assert next_poll_interval(5, 3) == 20
    assert next_poll_interval(5, -2) == 5
