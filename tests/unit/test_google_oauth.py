"""Unit coverage for the Google (Gemini CLI) OAuth client.

Focus: deterministic fake-HTTP behavior of the PKCE authorization-code flow on
Google's OAuth endpoints -- authorization URL and state generation (manual and
loopback), authorization-code exchange, refresh with refresh-token
preservation and the fixed ``invalid_grant`` message, userinfo identity,
expiry computation, the egress opt-in guard, and fixed credential-safe error
messages that never echo server text or tokens.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import parse_qs, urlparse

import aiohttp
import pytest

import app.core.clients.google_oauth as google_oauth_module
from app.core.clients.codex import CodexTransportError
from app.core.clients.google_oauth import (
    GOOGLE_OAUTH_AUTHORIZATION_URL,
    GOOGLE_OAUTH_CLIENT_ID,
    GOOGLE_OAUTH_CLIENT_SECRET,
    GOOGLE_OAUTH_MANUAL_REDIRECT_URI,
    GOOGLE_OAUTH_SCOPE,
    GOOGLE_OAUTH_TOKEN_URL,
    GOOGLE_TRANSPORT_ERROR_MESSAGE,
    GOOGLE_USERINFO_URL,
    GoogleOAuthError,
    build_authorization_url,
    exchange_google_authorization_code,
    fetch_google_user_identity,
    generate_pkce_pair,
    generate_state,
    loopback_redirect_uri,
    pkce_challenge,
    refresh_google_tokens,
)
from app.core.upstream_proxy import ResolvedProxyEndpoint, ResolvedUpstreamRoute

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
STATE = "a" * 64
CHALLENGE = "Kq3yf_m7TKMcidGNFejUfAA-mhcJcfOUhvJclL4RBn4"
ROUTE = ResolvedUpstreamRoute(
    mode="account_bound",
    pool_id="pool_gemini",
    endpoint=ResolvedProxyEndpoint("ep_gemini", "socks5", "proxy.test", 1080),
)
LEAKED_DESCRIPTION = "token=ya29.secret-value"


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

    def request(self, method: str, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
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
    monkeypatch.setattr(google_oauth_module, "lease_http_session", lease)
    return lease


def _codex_response(status: int, data: Any) -> Any:
    return SimpleNamespace(status_code=status, json=lambda: data)


def _form_body(call: dict[str, Any]) -> dict[str, list[str]]:
    return parse_qs(call["data"])


def _token_response(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "access_token": "at-1",
        "refresh_token": "rt-1",
        "expires_in": 3600,
        "scope": GOOGLE_OAUTH_SCOPE,
        "token_type": "Bearer",
    }
    data.update(overrides)
    return data


def _identity_response(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "account-123",
        "email": "dev@example.com",
        "name": "Dev",
        "verified_email": True,
    }
    data.update(overrides)
    return data


# -- constants ----------------------------------------------------------------


def test_constants_match_gemini_cli_published_facts() -> None:
    assert GOOGLE_OAUTH_CLIENT_ID == "681255809395-oo8ft2oprdrnp9e3aqf6av3hmdib135j.apps.googleusercontent.com"
    assert GOOGLE_OAUTH_CLIENT_SECRET == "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"
    assert GOOGLE_OAUTH_SCOPE == (
        "https://www.googleapis.com/auth/cloud-platform"
        " https://www.googleapis.com/auth/userinfo.email"
        " https://www.googleapis.com/auth/userinfo.profile"
    )


# -- URL and state generation -------------------------------------------------


def test_authorization_url_uses_manual_redirect_pkce_and_offline() -> None:
    url = build_authorization_url(state=STATE, code_challenge=CHALLENGE)

    parsed = urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "accounts.google.com"
    assert parsed.path == "/o/oauth2/v2/auth"
    assert GOOGLE_OAUTH_AUTHORIZATION_URL.endswith(parsed.path)
    query = parse_qs(parsed.query)
    assert query["response_type"] == ["code"]
    assert query["client_id"] == [GOOGLE_OAUTH_CLIENT_ID]
    assert query["redirect_uri"] == [GOOGLE_OAUTH_MANUAL_REDIRECT_URI]
    assert query["scope"] == [GOOGLE_OAUTH_SCOPE]
    assert query["access_type"] == ["offline"]
    assert query["code_challenge"] == [CHALLENGE]
    assert query["code_challenge_method"] == ["S256"]
    assert query["state"] == [STATE]
    assert url == build_authorization_url(state=STATE, code_challenge=CHALLENGE)


def test_authorization_url_accepts_loopback_redirect_and_scope_override() -> None:
    url = build_authorization_url(
        state=STATE,
        code_challenge=CHALLENGE,
        redirect_uri=loopback_redirect_uri(8765),
        scope="openid profile",
    )

    query = parse_qs(urlparse(url).query)
    assert query["redirect_uri"] == ["http://127.0.0.1:8765/oauth2callback"]
    assert query["scope"] == ["openid profile"]


def test_loopback_redirect_uri_builds_the_gemini_cli_callback_shape() -> None:
    assert loopback_redirect_uri(1) == "http://127.0.0.1:1/oauth2callback"
    assert loopback_redirect_uri(65535) == "http://127.0.0.1:65535/oauth2callback"


@pytest.mark.parametrize("port", [0, -1, 65536, 99999])
def test_loopback_redirect_uri_rejects_out_of_range_ports(port: int) -> None:
    with pytest.raises(ValueError, match="loopback port"):
        loopback_redirect_uri(port)


def test_pkce_pair_matches_s256_challenge() -> None:
    verifier, challenge = generate_pkce_pair()

    assert len(verifier) == 43
    assert challenge == pkce_challenge(verifier)
    assert challenge != verifier
    assert "=" not in challenge


def test_generate_state_is_64_hex_characters_and_unique() -> None:
    first = generate_state()
    second = generate_state()

    assert len(first) == 64
    assert len(second) == 64
    assert all(char in "0123456789abcdef" for char in first)
    assert first != second


# -- authorization-code exchange ----------------------------------------------


async def test_exchange_posts_pkce_grant_and_parses_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_token_response()))
    _install_session(monkeypatch, session)

    tokens = await exchange_google_authorization_code(
        code="auth-code-1",
        code_verifier="verifier-1",
        allow_direct_egress=True,
        now=NOW,
    )

    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == GOOGLE_OAUTH_TOKEN_URL
    body = _form_body(call)
    assert body["grant_type"] == ["authorization_code"]
    assert body["code"] == ["auth-code-1"]
    assert body["code_verifier"] == ["verifier-1"]
    assert body["client_id"] == [GOOGLE_OAUTH_CLIENT_ID]
    assert body["client_secret"] == [GOOGLE_OAUTH_CLIENT_SECRET]
    assert body["redirect_uri"] == [GOOGLE_OAUTH_MANUAL_REDIRECT_URI]
    assert tokens.access_token == "at-1"
    assert tokens.refresh_token == "rt-1"
    assert tokens.scope == GOOGLE_OAUTH_SCOPE
    assert tokens.expires_at == NOW.replace(tzinfo=None) + timedelta(seconds=3600)
    assert tokens.expires_at is not None and tokens.expires_at.tzinfo is None


async def test_exchange_requires_code_and_verifier_before_any_io(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_token_response()))
    _install_session(monkeypatch, session)

    with pytest.raises(GoogleOAuthError) as code_error:
        await exchange_google_authorization_code(code="", code_verifier="v", allow_direct_egress=True)
    assert code_error.value.code == "invalid_request"
    with pytest.raises(GoogleOAuthError) as verifier_error:
        await exchange_google_authorization_code(code="c", code_verifier="", allow_direct_egress=True)
    assert verifier_error.value.code == "invalid_request"
    assert session.calls == []


async def test_exchange_uses_explicit_redirect_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_token_response()))
    _install_session(monkeypatch, session)

    await exchange_google_authorization_code(
        code="auth-code-1",
        code_verifier="verifier-1",
        redirect_uri=loopback_redirect_uri(8765),
        allow_direct_egress=True,
    )

    assert _form_body(session.calls[0])["redirect_uri"] == ["http://127.0.0.1:8765/oauth2callback"]


async def test_exchange_maps_error_code_without_echoing_description(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=400, data={"error": "invalid_grant", "error_description": LEAKED_DESCRIPTION})
    )
    _install_session(monkeypatch, session)

    with pytest.raises(GoogleOAuthError) as exc_info:
        await exchange_google_authorization_code(code="c", code_verifier="v", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_grant"
    assert exc_info.value.message == "Google authorization code or refresh token was rejected"
    assert exc_info.value.status_code == 400
    assert LEAKED_DESCRIPTION not in str(exc_info.value)


async def test_exchange_rejects_success_response_without_access_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"token_type": "Bearer"}))
    _install_session(monkeypatch, session)

    with pytest.raises(GoogleOAuthError) as exc_info:
        await exchange_google_authorization_code(code="c", code_verifier="v", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == "Google auth response missing tokens"


@pytest.mark.parametrize(
    ("status", "data", "expected_code", "expected_message"),
    [
        (418, {"error": "some_future_error"}, "http_418", "Google auth request failed"),
        (400, {}, "http_400", "Google auth request failed"),
        (500, None, "http_500", "Google auth request failed"),
    ],
)
async def test_exchange_reduces_unknown_failures_to_status_codes(
    monkeypatch: pytest.MonkeyPatch, status: int, data: Any, expected_code: str, expected_message: str
) -> None:
    session = _FakeSession(response=_FakeResponse(status=status, data=data))
    _install_session(monkeypatch, session)

    with pytest.raises(GoogleOAuthError) as exc_info:
        await exchange_google_authorization_code(code="c", code_verifier="v", allow_direct_egress=True)
    assert exc_info.value.code == expected_code
    assert exc_info.value.message == expected_message


# -- refresh handling ---------------------------------------------------------


async def test_refresh_posts_refresh_grant_and_returns_rotated_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=200, data=_token_response(access_token="at-2", refresh_token="rt-2"))
    )
    _install_session(monkeypatch, session)

    tokens = await refresh_google_tokens(refresh_token="rt-1", allow_direct_egress=True, now=NOW)

    body = _form_body(session.calls[0])
    assert body["grant_type"] == ["refresh_token"]
    assert body["refresh_token"] == ["rt-1"]
    assert body["client_id"] == [GOOGLE_OAUTH_CLIENT_ID]
    assert body["client_secret"] == [GOOGLE_OAUTH_CLIENT_SECRET]
    assert tokens.access_token == "at-2"
    assert tokens.refresh_token == "rt-2"
    assert tokens.expires_at == NOW.replace(tzinfo=None) + timedelta(seconds=3600)


async def test_refresh_preserves_refresh_token_when_omitted(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=200, data=_token_response(access_token="at-2", refresh_token=None))
    )
    _install_session(monkeypatch, session)

    tokens = await refresh_google_tokens(refresh_token="rt-1", allow_direct_egress=True)

    assert tokens.refresh_token == "rt-1"
    assert tokens.access_token == "at-2"


async def test_refresh_rejects_invalid_grant_with_fixed_message(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=400, data={"error": "invalid_grant", "error_description": LEAKED_DESCRIPTION})
    )
    _install_session(monkeypatch, session)

    with pytest.raises(GoogleOAuthError) as exc_info:
        await refresh_google_tokens(refresh_token="rt-1", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_grant"
    assert exc_info.value.message == "Google authorization code or refresh token was rejected"
    assert LEAKED_DESCRIPTION not in str(exc_info.value)


async def test_refresh_requires_a_refresh_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_token_response()))
    _install_session(monkeypatch, session)

    with pytest.raises(GoogleOAuthError) as exc_info:
        await refresh_google_tokens(refresh_token="", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_request"
    assert session.calls == []


async def test_refresh_yields_no_expiry_when_expires_in_is_missing_or_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_token_response(expires_in=0)))
    _install_session(monkeypatch, session)

    tokens = await refresh_google_tokens(refresh_token="rt-1", allow_direct_egress=True)
    assert tokens.expires_at is None

    zero_free = _token_response()
    del zero_free["expires_in"]
    session_two = _FakeSession(response=_FakeResponse(status=200, data=zero_free))
    _install_session(monkeypatch, session_two)

    tokens = await refresh_google_tokens(refresh_token="rt-1", allow_direct_egress=True)
    assert tokens.expires_at is None


# -- userinfo identity --------------------------------------------------------


async def test_identity_gets_userinfo_with_bearer_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_identity_response()))
    _install_session(monkeypatch, session)

    identity = await fetch_google_user_identity(access_token="at-1", allow_direct_egress=True)

    call = session.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == GOOGLE_USERINFO_URL
    assert call["headers"]["Authorization"] == "Bearer at-1"
    assert identity.subject == "account-123"
    assert identity.email == "dev@example.com"
    assert identity.name == "Dev"


async def test_identity_rejects_rejected_token_with_fixed_message(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=401, data={"error": "invalid_token", "error_description": LEAKED_DESCRIPTION})
    )
    _install_session(monkeypatch, session)

    with pytest.raises(GoogleOAuthError) as exc_info:
        await fetch_google_user_identity(access_token="expired", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_token"
    assert exc_info.value.message == "Google access token was rejected"
    assert exc_info.value.status_code == 401
    assert LEAKED_DESCRIPTION not in str(exc_info.value)


async def test_identity_requires_an_access_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_identity_response()))
    _install_session(monkeypatch, session)

    with pytest.raises(GoogleOAuthError) as exc_info:
        await fetch_google_user_identity(access_token="", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_request"
    assert session.calls == []


async def test_identity_rejects_response_without_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"verified_email": True}))
    _install_session(monkeypatch, session)

    with pytest.raises(GoogleOAuthError) as exc_info:
        await fetch_google_user_identity(access_token="at-1", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == "Google userinfo response missing identity"


# -- egress guard -------------------------------------------------------------


async def test_exchanges_require_route_or_direct_egress_opt_in() -> None:
    # The guard raises before any network I/O, so no session is even needed.
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await exchange_google_authorization_code(code="c", code_verifier="v")
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await refresh_google_tokens(refresh_token="r")
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await fetch_google_user_identity(access_token="a")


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

    with pytest.raises(GoogleOAuthError) as exc_info:
        await refresh_google_tokens(refresh_token="rt-1", allow_direct_egress=True)
    assert exc_info.value.code == "transport_error"
    assert exc_info.value.message == GOOGLE_TRANSPORT_ERROR_MESSAGE
    assert "secret" not in str(exc_info.value)
    assert "oauth2.googleapis.com" not in str(exc_info.value)


async def test_transport_failures_are_logged_without_secrets(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    session = _FakeSession(error=aiohttp.ClientError("socks5://user:pass@gateway:1080 failed"))
    _install_session(monkeypatch, session)

    with pytest.raises(GoogleOAuthError):
        await fetch_google_user_identity(access_token="at-1", allow_direct_egress=True)

    assert "socks5://user:pass@gateway:1080" not in caplog.text
    assert "ClientError" in caplog.text


# -- routed path --------------------------------------------------------------


async def test_exchange_via_route() -> None:
    client = _FakeCodexClient(response=_codex_response(200, _token_response()))

    tokens = await exchange_google_authorization_code(
        code="auth-code-1", code_verifier="verifier-1", route=ROUTE, codex_client=cast(Any, client), now=NOW
    )

    assert len(client.calls) == 1
    assert client.calls[0]["method"] == "POST"
    assert client.calls[0]["url"] == GOOGLE_OAUTH_TOKEN_URL
    assert _form_body(client.calls[0])["grant_type"] == ["authorization_code"]
    assert client.closed == 0
    assert tokens.access_token == "at-1"
    assert tokens.expires_at == NOW.replace(tzinfo=None) + timedelta(seconds=3600)


async def test_identity_via_route_gets_userinfo() -> None:
    client = _FakeCodexClient(response=_codex_response(200, _identity_response()))

    identity = await fetch_google_user_identity(access_token="at-1", route=ROUTE, codex_client=cast(Any, client))

    assert client.calls[0]["method"] == "GET"
    assert client.calls[0]["url"] == GOOGLE_USERINFO_URL
    assert client.closed == 0
    assert identity.email == "dev@example.com"


async def test_route_error_response_maps_allowlisted_code() -> None:
    client = _FakeCodexClient(response=_codex_response(400, {"error": "invalid_grant", "error_description": "leak"}))

    with pytest.raises(GoogleOAuthError) as exc_info:
        await refresh_google_tokens(refresh_token="rt-1", route=ROUTE, codex_client=cast(Any, client))
    assert exc_info.value.code == "invalid_grant"
    assert "leak" not in str(exc_info.value)


async def test_route_transport_error_maps_to_fixed_message() -> None:
    client = _FakeCodexClient(error=CodexTransportError("proxy credential leak"))

    with pytest.raises(GoogleOAuthError) as exc_info:
        await refresh_google_tokens(refresh_token="rt-1", route=ROUTE, codex_client=cast(Any, client))
    assert exc_info.value.code == "transport_error"
    assert exc_info.value.message == GOOGLE_TRANSPORT_ERROR_MESSAGE
    assert "leak" not in str(exc_info.value)


async def test_route_client_is_owned_and_closed_when_not_injected(monkeypatch: pytest.MonkeyPatch) -> None:
    constructed: list[_FakeCodexClient] = []

    def _owned_factory(_session: object) -> _FakeCodexClient:
        client = _FakeCodexClient(response=_codex_response(200, _token_response()))
        constructed.append(client)
        return client

    monkeypatch.setattr(google_oauth_module, "CodexClient", _owned_factory)
    monkeypatch.setattr(google_oauth_module, "create_codex_session", lambda: object())

    tokens = await refresh_google_tokens(refresh_token="rt-1", route=ROUTE)

    assert tokens.refresh_token == "rt-1"
    assert constructed[0].closed == 1
