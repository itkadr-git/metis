"""Unit coverage for the Antigravity auth/usage client.

Focus: deterministic fake-HTTP behavior of the PKCE authorization-code flow
against Google's OAuth endpoints with the published Antigravity client
identity, and of the daily cloudcode probes (``loadCodeAssist``, the
``onboardUser`` long-running operation, ``fetchAvailableModels`` and
``retrieveUserQuotaSummary``). Covers the distinct lifecycle error types
(``invalid_grant`` and Terms-of-Service violations), bounded response reads,
the egress opt-in guard, and credential-safe errors and logs that never echo
tokens, upstream text or proxy credentials.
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

import app.core.clients.antigravity as antigravity_module
from app.core.clients.antigravity import (
    ANTIGRAVITY_AVAILABLE_MODELS_PATH,
    ANTIGRAVITY_CLOUDCODE_API_VERSION,
    ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL,
    ANTIGRAVITY_DEFAULT_TIER,
    ANTIGRAVITY_IDE_TYPE,
    ANTIGRAVITY_INVALID_GRANT_MESSAGE,
    ANTIGRAVITY_LOAD_CODE_ASSIST_MODE,
    ANTIGRAVITY_LOAD_CODE_ASSIST_PATH,
    ANTIGRAVITY_MAX_RESPONSE_BYTES,
    ANTIGRAVITY_OAUTH_AUTHORIZATION_URL,
    ANTIGRAVITY_OAUTH_CALLBACK_PORT,
    ANTIGRAVITY_OAUTH_CLIENT_ID,
    ANTIGRAVITY_OAUTH_CLIENT_SECRET,
    ANTIGRAVITY_OAUTH_SCOPE,
    ANTIGRAVITY_OAUTH_TOKEN_URL,
    ANTIGRAVITY_ONBOARD_USER_PATH,
    ANTIGRAVITY_QUOTA_SUMMARY_PATH,
    ANTIGRAVITY_TOS_VIOLATION_MESSAGE,
    ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE,
    AntigravityClientError,
    AntigravityEligibilityVerdict,
    AntigravityInvalidGrantError,
    AntigravityTOSViolationError,
    build_authorization_url,
    callback_redirect_uri,
    exchange_authorization_code,
    fetch_available_models,
    fetch_quota_summary,
    generate_pkce_pair,
    generate_state,
    is_local_project_id,
    load_code_assist,
    normalize_quota_project_id,
    onboard_user,
    pkce_challenge,
    refresh_tokens,
)
from app.core.clients.codex import CodexTransportError
from app.core.upstream_proxy import ResolvedProxyEndpoint, ResolvedUpstreamRoute

pytestmark = pytest.mark.unit

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
STATE = "a" * 64
CHALLENGE = "Kq3yf_m7TKMcidGNFejUfAA-mhcJcfOUhvJclL4RBn4"
ROUTE = ResolvedUpstreamRoute(
    mode="account_bound",
    pool_id="pool_antigravity",
    endpoint=ResolvedProxyEndpoint("ep_antigravity", "socks5", "proxy.test", 1080),
)
LEAKED_DESCRIPTION = "token=ya29.secret-value"
ACCESS_TOKEN = "at-antigravity-1"
REFRESH_TOKEN = "rt-antigravity-1"
PROJECT_ID = "proj-antigravity-1"


class _FakeResponse:
    def __init__(self, *, status: int, data: Any = None, content: bytes | None = None) -> None:
        self.status = status
        self._data = data
        if content is not None:
            self.content = content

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
    def __init__(
        self,
        *,
        response: _FakeResponse | None = None,
        error: BaseException | None = None,
        responses: list[_FakeResponse] | None = None,
    ) -> None:
        if responses is not None:
            self._queue: list[Any] = list(responses)
        elif response is not None:
            self._queue = [response]
        else:
            self._queue = []
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        if self._error is not None:
            raise self._error
        assert self._queue, "unexpected additional HTTP request"
        return cast(_FakeResponse, self._queue.pop(0))

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        return self.request("POST", url, **kwargs)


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
    def __init__(
        self,
        *,
        response: Any = None,
        error: BaseException | None = None,
        responses: list[Any] | None = None,
    ) -> None:
        if responses is not None:
            self._queue: list[Any] = list(responses)
        elif response is not None:
            self._queue = [response]
        else:
            self._queue = []
        self._error = error
        self.calls: list[dict[str, Any]] = []
        self.closed = 0

    async def request(self, method: str, url: str, *, route: Any, **kwargs: Any) -> Any:
        del route
        self.calls.append({"method": method, "url": url, **kwargs})
        if self._error is not None:
            raise self._error
        assert self._queue, "unexpected additional routed request"
        return self._queue.pop(0)

    async def close(self) -> None:
        self.closed += 1


def _install_session(monkeypatch: pytest.MonkeyPatch, session: _FakeSession) -> _SessionLease:
    lease = _SessionLease(session)
    monkeypatch.setattr(antigravity_module, "lease_http_session", lease)
    return lease


def _codex_response(status: int, data: Any) -> Any:
    return SimpleNamespace(status_code=status, content=json.dumps(data).encode("utf-8"))


def _form_body(call: dict[str, Any]) -> dict[str, list[str]]:
    return parse_qs(call["data"])


def _token_response(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "access_token": ACCESS_TOKEN,
        "refresh_token": REFRESH_TOKEN,
        "expires_in": 3600,
        "scope": ANTIGRAVITY_OAUTH_SCOPE,
        "token_type": "Bearer",
    }
    data.update(overrides)
    return data


def _rpc_error(*, status: str, reason: str | None = None, code: int = 7) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "status": status, "message": "upstream denial text"}
    if reason is not None:
        error["details"] = [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}]
    return {"error": error}


# -- constants ----------------------------------------------------------------


def test_constants_match_published_antigravity_facts() -> None:
    assert ANTIGRAVITY_OAUTH_CLIENT_ID == ("1071006060591-tmhssin2h21lcre235vtolojh4g403ep.apps.googleusercontent.com")
    assert ANTIGRAVITY_OAUTH_CLIENT_SECRET == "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"
    assert ANTIGRAVITY_OAUTH_CALLBACK_PORT == 51121
    assert ANTIGRAVITY_OAUTH_SCOPE == (
        "https://www.googleapis.com/auth/cloud-platform"
        " https://www.googleapis.com/auth/userinfo.email"
        " https://www.googleapis.com/auth/userinfo.profile"
        " https://www.googleapis.com/auth/aicode"
        " https://www.googleapis.com/auth/cclog"
        " https://www.googleapis.com/auth/experimentsandconfigs"
    )


def test_cloudcode_constants_match_published_facts() -> None:
    assert ANTIGRAVITY_OAUTH_AUTHORIZATION_URL == "https://accounts.google.com/o/oauth2/v2/auth"
    assert ANTIGRAVITY_OAUTH_TOKEN_URL == "https://oauth2.googleapis.com/token"
    assert ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL == "https://daily-cloudcode-pa.googleapis.com"
    assert ANTIGRAVITY_CLOUDCODE_API_VERSION == "v1internal"
    assert ANTIGRAVITY_LOAD_CODE_ASSIST_PATH == "/v1internal:loadCodeAssist"
    assert ANTIGRAVITY_ONBOARD_USER_PATH == "/v1internal:onboardUser"
    assert ANTIGRAVITY_AVAILABLE_MODELS_PATH == "/v1internal:fetchAvailableModels"
    assert ANTIGRAVITY_QUOTA_SUMMARY_PATH == "/v1internal:retrieveUserQuotaSummary"
    assert ANTIGRAVITY_LOAD_CODE_ASSIST_MODE == "FULL_ELIGIBILITY_CHECK"
    assert ANTIGRAVITY_IDE_TYPE == "ANTIGRAVITY"
    assert ANTIGRAVITY_DEFAULT_TIER == "free-tier"


# -- URL, PKCE and project-id helpers -----------------------------------------


def test_authorization_url_uses_callback_redirect_pkce_and_consent() -> None:
    url = build_authorization_url(state=STATE, code_challenge=CHALLENGE)

    parsed = urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "accounts.google.com"
    assert parsed.path == "/o/oauth2/v2/auth"
    query = parse_qs(parsed.query)
    assert query["response_type"] == ["code"]
    assert query["client_id"] == [ANTIGRAVITY_OAUTH_CLIENT_ID]
    assert query["redirect_uri"] == ["http://localhost:51121/oauth-callback"]
    assert query["scope"] == [ANTIGRAVITY_OAUTH_SCOPE]
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["consent"]
    assert query["code_challenge"] == [CHALLENGE]
    assert query["code_challenge_method"] == ["S256"]
    assert query["state"] == [STATE]
    assert url == build_authorization_url(state=STATE, code_challenge=CHALLENGE)


def test_authorization_url_accepts_redirect_and_scope_overrides() -> None:
    url = build_authorization_url(
        state=STATE,
        code_challenge=CHALLENGE,
        redirect_uri=callback_redirect_uri(9000),
        scope="openid profile",
        client_id="other-client",
    )

    query = parse_qs(urlparse(url).query)
    assert query["redirect_uri"] == ["http://localhost:9000/oauth-callback"]
    assert query["scope"] == ["openid profile"]
    assert query["client_id"] == ["other-client"]


@pytest.mark.parametrize("state", ["", "   "])
def test_authorization_url_requires_a_state(state: str) -> None:
    with pytest.raises(ValueError, match="state"):
        build_authorization_url(state=state, code_challenge=CHALLENGE)


@pytest.mark.parametrize("challenge", ["", "   "])
def test_authorization_url_requires_a_pkce_challenge(challenge: str) -> None:
    with pytest.raises(ValueError, match="challenge"):
        build_authorization_url(state=STATE, code_challenge=challenge)


def test_callback_redirect_uri_shapes() -> None:
    assert callback_redirect_uri() == "http://localhost:51121/oauth-callback"
    assert callback_redirect_uri(1) == "http://localhost:1/oauth-callback"
    assert callback_redirect_uri(65535) == "http://localhost:65535/oauth-callback"


@pytest.mark.parametrize("port", [0, -1, 65536, 99999])
def test_callback_redirect_uri_rejects_out_of_range_ports(port: int) -> None:
    with pytest.raises(ValueError, match="callback port"):
        callback_redirect_uri(port)


def test_pkce_pair_matches_s256_challenge() -> None:
    verifier, challenge = generate_pkce_pair()

    assert len(verifier) == 128
    assert challenge == pkce_challenge(verifier)
    assert challenge != verifier
    assert "=" not in verifier and "=" not in challenge


def test_generate_state_is_hex_and_unique() -> None:
    first = generate_state()
    second = generate_state()

    assert len(first) == 64
    assert len(second) == 64
    assert all(char in "0123456789abcdef" for char in first)
    assert first != second


def test_normalize_quota_project_id_strips_prefix_and_drops_placeholders() -> None:
    assert normalize_quota_project_id(" projects/my-project ") == "my-project"
    assert normalize_quota_project_id("PROJECTS/upper") == "upper"
    assert normalize_quota_project_id("agy-sobi-project") == ""
    assert normalize_quota_project_id("projects/outside-of-project") == ""
    assert normalize_quota_project_id("a/b") == ""
    assert normalize_quota_project_id("") == ""
    assert is_local_project_id("default-cli-project") is True
    assert is_local_project_id("real-project") is False


# -- authorization-code exchange ----------------------------------------------


async def test_exchange_posts_pkce_grant_and_parses_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_token_response()))
    _install_session(monkeypatch, session)

    tokens = await exchange_authorization_code(
        code="auth-code-1", code_verifier="verifier-1", allow_direct_egress=True, now=NOW
    )

    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == ANTIGRAVITY_OAUTH_TOKEN_URL
    body = _form_body(call)
    assert body["grant_type"] == ["authorization_code"]
    assert body["code"] == ["auth-code-1"]
    assert body["code_verifier"] == ["verifier-1"]
    assert body["client_id"] == [ANTIGRAVITY_OAUTH_CLIENT_ID]
    assert body["client_secret"] == [ANTIGRAVITY_OAUTH_CLIENT_SECRET]
    assert body["redirect_uri"] == ["http://localhost:51121/oauth-callback"]
    assert tokens.access_token == ACCESS_TOKEN
    assert tokens.refresh_token == REFRESH_TOKEN
    assert tokens.scope == ANTIGRAVITY_OAUTH_SCOPE
    assert tokens.expires_at == NOW.replace(tzinfo=None) + timedelta(seconds=3600)
    assert tokens.expires_at is not None and tokens.expires_at.tzinfo is None


async def test_exchange_requires_code_and_verifier_before_any_io(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_token_response()))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as code_error:
        await exchange_authorization_code(code="", code_verifier="v", allow_direct_egress=True)
    assert code_error.value.code == "invalid_request"
    with pytest.raises(AntigravityClientError) as verifier_error:
        await exchange_authorization_code(code="c", code_verifier="", allow_direct_egress=True)
    assert verifier_error.value.code == "invalid_request"
    assert session.calls == []


async def test_exchange_uses_explicit_redirect_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_token_response()))
    _install_session(monkeypatch, session)

    await exchange_authorization_code(
        code="auth-code-1",
        code_verifier="verifier-1",
        redirect_uri=callback_redirect_uri(9000),
        allow_direct_egress=True,
    )

    assert _form_body(session.calls[0])["redirect_uri"] == ["http://localhost:9000/oauth-callback"]


async def test_exchange_invalid_grant_maps_to_the_lifecycle_error(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=400, data={"error": "invalid_grant", "error_description": LEAKED_DESCRIPTION})
    )
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityInvalidGrantError) as exc_info:
        await exchange_authorization_code(code="c", code_verifier="v", allow_direct_egress=True)
    assert isinstance(exc_info.value, AntigravityClientError)
    assert not isinstance(exc_info.value, AntigravityTOSViolationError)
    assert exc_info.value.code == "invalid_grant"
    assert exc_info.value.message == ANTIGRAVITY_INVALID_GRANT_MESSAGE
    assert exc_info.value.status_code == 400
    assert LEAKED_DESCRIPTION not in str(exc_info.value)


async def test_exchange_rejects_success_response_without_access_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"token_type": "Bearer"}))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await exchange_authorization_code(code="c", code_verifier="v", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == "Antigravity auth response missing tokens"


@pytest.mark.parametrize(
    ("status", "data", "expected_code", "expected_message"),
    [
        (418, {"error": "some_future_error"}, "http_418", "Antigravity auth request failed"),
        (400, {}, "http_400", "Antigravity auth request failed"),
        (500, None, "http_500", "Antigravity auth request failed"),
    ],
)
async def test_exchange_reduces_unknown_failures_to_status_codes(
    monkeypatch: pytest.MonkeyPatch, status: int, data: Any, expected_code: str, expected_message: str
) -> None:
    session = _FakeSession(response=_FakeResponse(status=status, data=data))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await exchange_authorization_code(code="c", code_verifier="v", allow_direct_egress=True)
    assert exc_info.value.code == expected_code
    assert exc_info.value.message == expected_message


async def test_exchange_allowlisted_code_keeps_fixed_message(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=400, data={"error": "unauthorized_client"}))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await exchange_authorization_code(code="c", code_verifier="v", allow_direct_egress=True)
    assert type(exc_info.value) is AntigravityClientError
    assert exc_info.value.code == "unauthorized_client"
    assert exc_info.value.message == "Antigravity client is not authorized for this grant"


# -- refresh handling ---------------------------------------------------------


async def test_refresh_posts_refresh_grant_and_returns_rotated_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=200, data=_token_response(access_token="at-2", refresh_token="rt-2"))
    )
    _install_session(monkeypatch, session)

    tokens = await refresh_tokens(refresh_token=REFRESH_TOKEN, allow_direct_egress=True, now=NOW)

    body = _form_body(session.calls[0])
    assert body["grant_type"] == ["refresh_token"]
    assert body["refresh_token"] == [REFRESH_TOKEN]
    assert body["client_id"] == [ANTIGRAVITY_OAUTH_CLIENT_ID]
    assert body["client_secret"] == [ANTIGRAVITY_OAUTH_CLIENT_SECRET]
    assert "code_verifier" not in body
    assert tokens.access_token == "at-2"
    assert tokens.refresh_token == "rt-2"
    assert tokens.expires_at == NOW.replace(tzinfo=None) + timedelta(seconds=3600)


async def test_refresh_preserves_refresh_token_when_omitted(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=200, data=_token_response(access_token="at-2", refresh_token=None))
    )
    _install_session(monkeypatch, session)

    tokens = await refresh_tokens(refresh_token=REFRESH_TOKEN, allow_direct_egress=True)

    assert tokens.refresh_token == REFRESH_TOKEN
    assert tokens.access_token == "at-2"


async def test_refresh_invalid_grant_maps_to_the_lifecycle_error(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=400, data={"error": "invalid_grant", "error_description": LEAKED_DESCRIPTION})
    )
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityInvalidGrantError) as exc_info:
        await refresh_tokens(refresh_token=REFRESH_TOKEN, allow_direct_egress=True)
    assert exc_info.value.code == "invalid_grant"
    assert exc_info.value.message == ANTIGRAVITY_INVALID_GRANT_MESSAGE
    assert LEAKED_DESCRIPTION not in str(exc_info.value)


async def test_refresh_requires_a_refresh_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_token_response()))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await refresh_tokens(refresh_token="", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_request"
    assert session.calls == []


async def test_refresh_yields_no_expiry_when_expires_in_is_missing_or_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_token_response(expires_in=0)))
    _install_session(monkeypatch, session)

    tokens = await refresh_tokens(refresh_token=REFRESH_TOKEN, allow_direct_egress=True)
    assert tokens.expires_at is None

    missing = _token_response()
    del missing["expires_in"]
    session_two = _FakeSession(response=_FakeResponse(status=200, data=missing))
    _install_session(monkeypatch, session_two)

    tokens = await refresh_tokens(refresh_token=REFRESH_TOKEN, allow_direct_egress=True)
    assert tokens.expires_at is None


# -- loadCodeAssist -----------------------------------------------------------


async def test_load_code_assist_posts_documented_body_and_parses(monkeypatch: pytest.MonkeyPatch) -> None:
    data = {
        "cloudaicompanionProject": PROJECT_ID,
        "currentTier": {"id": "gk-pro"},
        "paidTier": {"id": "tier-pro"},
        "allowedTiers": [{"id": "free-tier", "isDefault": True}, {"id": "tier-pro"}],
    }
    session = _FakeSession(response=_FakeResponse(status=200, data=data))
    _install_session(monkeypatch, session)

    result = await load_code_assist(ACCESS_TOKEN, allow_direct_egress=True)

    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == f"{ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL}{ANTIGRAVITY_LOAD_CODE_ASSIST_PATH}"
    assert call["headers"]["Authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["json"] == {
        "metadata": {"ideType": "ANTIGRAVITY"},
        "mode": "FULL_ELIGIBILITY_CHECK",
    }
    assert result.project_id == PROJECT_ID
    assert result.current_tier == "gk-pro"
    assert result.paid_tier == "tier-pro"
    assert result.default_tier == "free-tier"


async def test_load_code_assist_sends_normalized_project(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"currentTier": {"id": "gk-pro"}}))
    _install_session(monkeypatch, session)

    result = await load_code_assist(ACCESS_TOKEN, project=f"projects/{PROJECT_ID}", allow_direct_egress=True)

    assert session.calls[0]["json"]["cloudaicompanionProject"] == PROJECT_ID
    assert result.project_id is None
    assert result.default_tier == "gk-pro"


async def test_load_code_assist_drops_local_placeholder_project(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"cloudaicompanionProject": "agy-sobi-project"}))
    _install_session(monkeypatch, session)

    result = await load_code_assist(ACCESS_TOKEN, project="agy-sobi-project", allow_direct_egress=True)

    assert "cloudaicompanionProject" not in session.calls[0]["json"]
    assert result.project_id is None
    assert result.default_tier == ANTIGRAVITY_DEFAULT_TIER


async def test_load_code_assist_requires_an_access_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={}))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await load_code_assist("", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_request"
    assert session.calls == []


async def test_load_code_assist_in_band_rpc_error_on_200_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_rpc_error(status="RESOURCE_EXHAUSTED", code=8)))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await load_code_assist(ACCESS_TOKEN, allow_direct_egress=True)
    assert type(exc_info.value) is AntigravityClientError
    assert exc_info.value.code == "RESOURCE_EXHAUSTED"
    assert exc_info.value.status_code == 200
    assert exc_info.value.message == "Antigravity loadCodeAssist request failed"
    assert "upstream denial text" not in str(exc_info.value)


async def test_load_code_assist_tos_reason_maps_to_the_lifecycle_error(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=403, data=_rpc_error(status="PERMISSION_DENIED", reason="TOS_VIOLATION"))
    )
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityTOSViolationError) as exc_info:
        await load_code_assist(ACCESS_TOKEN, allow_direct_egress=True)
    assert isinstance(exc_info.value, AntigravityClientError)
    assert not isinstance(exc_info.value, AntigravityInvalidGrantError)
    assert exc_info.value.code == "tos_violation"
    assert exc_info.value.message == ANTIGRAVITY_TOS_VIOLATION_MESSAGE
    assert exc_info.value.status_code == 403
    assert "upstream denial text" not in str(exc_info.value)
    assert "TOS_VIOLATION" not in str(exc_info.value)


@pytest.mark.parametrize(
    ("status", "reason", "expected_code"),
    [
        (403, "PERMISSION_DENIED", "PERMISSION_DENIED"),
        (403, None, "PERMISSION_DENIED"),
    ],
)
async def test_cloudcode_non_tos_failures_map_to_protocol_codes(
    monkeypatch: pytest.MonkeyPatch, status: int, reason: str | None, expected_code: str
) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=status, data=_rpc_error(status="PERMISSION_DENIED", reason=reason))
    )
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await load_code_assist(ACCESS_TOKEN, allow_direct_egress=True)
    assert type(exc_info.value) is AntigravityClientError
    assert exc_info.value.code == expected_code
    assert exc_info.value.status_code == status
    assert exc_info.value.message == "Antigravity loadCodeAssist request failed"


# -- onboardUser LRO ----------------------------------------------------------


def _onboard_done() -> dict[str, Any]:
    return {"done": True, "response": {"cloudaicompanionProject": PROJECT_ID}}


def _onboard_pending(name: str = "operations/onboard-1") -> dict[str, Any]:
    return {"done": False, "name": name}


async def test_onboard_user_returns_completed_project_without_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_onboard_done()))
    _install_session(monkeypatch, session)

    project = await onboard_user(ACCESS_TOKEN, tier_id="free-tier", poll_interval_seconds=0, allow_direct_egress=True)

    assert project == PROJECT_ID
    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == f"{ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL}{ANTIGRAVITY_ONBOARD_USER_PATH}"
    assert call["json"] == {"tierId": "free-tier", "metadata": {"ideType": "ANTIGRAVITY"}}


async def test_onboard_user_polls_lro_until_done(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        responses=[_FakeResponse(status=200, data=_onboard_pending()), _FakeResponse(status=200, data=_onboard_done())]
    )
    _install_session(monkeypatch, session)

    project = await onboard_user(ACCESS_TOKEN, tier_id="free-tier", poll_interval_seconds=0, allow_direct_egress=True)

    assert project == PROJECT_ID
    assert len(session.calls) == 2
    poll = session.calls[1]
    assert poll["method"] == "GET"
    assert poll["url"] == f"{ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL}/v1internal/operations/onboard-1"
    assert "json" not in poll
    assert poll["headers"]["Authorization"] == f"Bearer {ACCESS_TOKEN}"


async def test_onboard_user_strips_version_prefix_from_operation_name(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        responses=[
            _FakeResponse(status=200, data=_onboard_pending(name="/v1internal/operations/onboard-2")),
            _FakeResponse(status=200, data=_onboard_done()),
        ]
    )
    _install_session(monkeypatch, session)

    project = await onboard_user(ACCESS_TOKEN, tier_id="free-tier", poll_interval_seconds=0, allow_direct_egress=True)

    assert project == PROJECT_ID
    assert session.calls[1]["url"] == f"{ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL}/v1internal/operations/onboard-2"


@pytest.mark.parametrize("name", ["../../secret", "operations/x?next=y", "operations/a b", "ops/x#frag"])
async def test_onboard_user_rejects_invalid_operation_names(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    session = _FakeSession(
        responses=[
            _FakeResponse(status=200, data=_onboard_pending(name=name)),
            _FakeResponse(status=200, data=_onboard_done()),
        ]
    )
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await onboard_user(ACCESS_TOKEN, tier_id="free-tier", poll_interval_seconds=0, allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert len(session.calls) == 1


async def test_onboard_user_done_without_project_is_invalid_response(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(responses=[_FakeResponse(status=200, data={"done": True, "response": {}})])
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await onboard_user(ACCESS_TOKEN, tier_id="free-tier", poll_interval_seconds=0, allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == "Antigravity onboarding response missing project"
    assert len(session.calls) == 1


async def test_onboard_user_deadline_stops_polling_without_duplicate_post(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_onboard_pending()))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await onboard_user(
            ACCESS_TOKEN,
            tier_id="free-tier",
            poll_interval_seconds=0,
            operation_timeout_seconds=0,
            allow_direct_egress=True,
        )
    assert exc_info.value.code == "deadline_exceeded"
    assert exc_info.value.message == "Antigravity onboarding did not complete in time"
    assert len(session.calls) == 1
    assert session.calls[0]["method"] == "POST"


async def test_onboard_user_attempt_cap_stops_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(
        responses=[
            _FakeResponse(status=200, data=_onboard_pending()),
            _FakeResponse(status=200, data=_onboard_pending()),
            _FakeResponse(status=200, data=_onboard_pending()),
        ]
    )
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await onboard_user(
            ACCESS_TOKEN,
            tier_id="free-tier",
            poll_interval_seconds=0,
            max_poll_attempts=2,
            allow_direct_egress=True,
        )
    assert exc_info.value.code == "deadline_exceeded"
    assert len(session.calls) == 3
    assert [call["method"] for call in session.calls] == ["POST", "GET", "GET"]


async def test_onboard_user_requires_tier_and_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_onboard_done()))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as tier_error:
        await onboard_user(ACCESS_TOKEN, tier_id="", allow_direct_egress=True)
    assert tier_error.value.code == "invalid_request"
    with pytest.raises(AntigravityClientError) as token_error:
        await onboard_user("", tier_id="free-tier", allow_direct_egress=True)
    assert token_error.value.code == "invalid_request"
    assert session.calls == []


# -- fetchAvailableModels -----------------------------------------------------


async def test_fetch_available_models_parses_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    data = {
        "models": {"gemini-3-pro": {"displayName": "Gemini 3 Pro"}, "gemini-3-flash": None},
        "webSearchModelIds": ["gs-web", "gs-pro"],
    }
    session = _FakeSession(response=_FakeResponse(status=200, data=data))
    _install_session(monkeypatch, session)

    models = await fetch_available_models(ACCESS_TOKEN, allow_direct_egress=True)

    assert session.calls[0]["json"] == {}
    assert models.model_ids == ("gemini-3-flash", "gemini-3-pro")
    assert models.web_search_model_ids == ("gs-web", "gs-pro")


async def test_fetch_available_models_sends_project_and_omits_placeholder(monkeypatch: pytest.MonkeyPatch) -> None:
    data = {"models": {"gemini-3-pro": {}}}
    session = _FakeSession(responses=[_FakeResponse(status=200, data=data), _FakeResponse(status=200, data=data)])
    _install_session(monkeypatch, session)

    await fetch_available_models(ACCESS_TOKEN, project=f"projects/{PROJECT_ID}", allow_direct_egress=True)
    await fetch_available_models(ACCESS_TOKEN, project="agy-sobi-project", allow_direct_egress=True)

    assert session.calls[0]["json"] == {"project": PROJECT_ID}
    assert session.calls[1]["json"] == {}


@pytest.mark.parametrize("data", [{"models": ["not", "an", "object"]}, {"webSearchModelIds": "not-a-list"}])
async def test_fetch_available_models_rejects_malformed_payloads(
    monkeypatch: pytest.MonkeyPatch, data: dict[str, Any]
) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=data))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await fetch_available_models(ACCESS_TOKEN, allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"


async def test_fetch_available_models_accepts_an_empty_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={}))
    _install_session(monkeypatch, session)

    models = await fetch_available_models(ACCESS_TOKEN, allow_direct_egress=True)
    assert models.model_ids == ()
    assert models.web_search_model_ids == ()


async def test_fetch_available_models_rejects_a_null_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, content=b"null"))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await fetch_available_models(ACCESS_TOKEN, allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == "Antigravity cloudcode response invalid"


async def test_cloudcode_html_error_body_reduces_to_the_status_code(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=502, content=b"<html>gateway</html>"))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await load_code_assist(ACCESS_TOKEN, allow_direct_egress=True)
    assert exc_info.value.code == "http_502"
    assert exc_info.value.status_code == 502
    assert "gateway" not in str(exc_info.value)


async def test_fetch_available_models_requires_an_access_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"models": {}}))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await fetch_available_models("", allow_direct_egress=True)
    assert exc_info.value.code == "invalid_request"
    assert session.calls == []


# -- retrieveUserQuotaSummary -------------------------------------------------


def _quota_response() -> dict[str, Any]:
    return {
        "groups": [
            {
                "buckets": [
                    {
                        "model": {"modelId": "gemini-3-pro", "displayName": "Gemini 3 Pro"},
                        "remainingFraction": 0.5,
                        "resetTime": "2026-01-02T00:00:00Z",
                        "quotaType": "REQUESTS",
                    },
                    {"modelId": "gemini-3-flash", "remaining_fraction": "0.25"},
                    {"resetTime": "2026-01-02T00:00:00Z"},
                    {"unrelated": 1},
                ]
            },
            {"not_buckets": True},
        ],
        "summary": [
            {"key": "credits", "label": "Credits", "value": 12.5, "unit": "count"},
            {"key": "bad", "label": 1, "value": 3},
        ],
    }


async def test_fetch_quota_summary_parses_buckets_and_metrics(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_quota_response()))
    _install_session(monkeypatch, session)

    summary = await fetch_quota_summary(ACCESS_TOKEN, project=PROJECT_ID, allow_direct_egress=True)

    assert session.calls[0]["url"] == f"{ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL}{ANTIGRAVITY_QUOTA_SUMMARY_PATH}"
    assert session.calls[0]["json"] == {"project": PROJECT_ID}
    assert len(summary.buckets) == 3
    first = summary.buckets[0]
    assert first.model_id == "gemini-3-pro"
    assert first.display_name == "Gemini 3 Pro"
    assert first.remaining_fraction == 0.5
    assert first.reset_time == "2026-01-02T00:00:00Z"
    assert first.quota_type == "REQUESTS"
    assert summary.buckets[1].model_id == "gemini-3-flash"
    assert summary.buckets[1].remaining_fraction == 0.25
    assert summary.buckets[2].reset_time == "2026-01-02T00:00:00Z"
    assert summary.buckets[2].remaining_fraction is None
    assert len(summary.metrics) == 1
    assert summary.metrics[0].key == "credits"
    assert summary.metrics[0].value == 12.5
    assert summary.metrics[0].unit == "count"


async def test_fetch_quota_summary_requires_project_and_token(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data=_quota_response()))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as project_error:
        await fetch_quota_summary(ACCESS_TOKEN, project="  ", allow_direct_egress=True)
    assert project_error.value.code == "invalid_request"
    with pytest.raises(AntigravityClientError) as token_error:
        await fetch_quota_summary("", project=PROJECT_ID, allow_direct_egress=True)
    assert token_error.value.code == "invalid_request"
    assert session.calls == []


async def test_fetch_quota_summary_rejects_empty_quota_data(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, data={"groups": [], "summary": []}))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await fetch_quota_summary(ACCESS_TOKEN, project=PROJECT_ID, allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == "Antigravity quota summary response missing quota data"


@pytest.mark.parametrize(
    ("reason", "expected_type"),
    [
        ("TOS_VIOLATION", AntigravityTOSViolationError),
        ("WORKSPACE_TOS_VIOLATION_CONTACT_SUPPORT", AntigravityTOSViolationError),
    ],
)
async def test_quota_tos_reasons_map_to_the_lifecycle_error(
    monkeypatch: pytest.MonkeyPatch, reason: str, expected_type: type[AntigravityClientError]
) -> None:
    session = _FakeSession(
        response=_FakeResponse(status=403, data=_rpc_error(status="PERMISSION_DENIED", reason=reason))
    )
    _install_session(monkeypatch, session)

    with pytest.raises(expected_type) as exc_info:
        await fetch_quota_summary(ACCESS_TOKEN, project=PROJECT_ID, allow_direct_egress=True)
    assert exc_info.value.code == "tos_violation"
    assert exc_info.value.message == ANTIGRAVITY_TOS_VIOLATION_MESSAGE
    assert "upstream denial text" not in str(exc_info.value)


# -- egress guard -------------------------------------------------------------


async def test_exchanges_require_route_or_direct_egress_opt_in() -> None:
    # The guard raises before any network I/O, so no session is even needed.
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await exchange_authorization_code(code="c", code_verifier="v")
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await refresh_tokens(refresh_token="r")
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await load_code_assist("a")
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await onboard_user("a", tier_id="free-tier")
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await fetch_available_models("a")
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await fetch_quota_summary("a", project="p")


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

    with pytest.raises(AntigravityClientError) as exc_info:
        await refresh_tokens(refresh_token=REFRESH_TOKEN, allow_direct_egress=True)
    assert exc_info.value.code == "transport_error"
    assert exc_info.value.message == ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE
    assert "secret" not in str(exc_info.value)
    assert "oauth2.googleapis.com" not in str(exc_info.value)


async def test_transport_failures_are_logged_without_secrets(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    session = _FakeSession(error=aiohttp.ClientError("socks5://user:pass@gateway:1080 failed"))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError):
        await load_code_assist(ACCESS_TOKEN, allow_direct_egress=True)

    assert "socks5://user:pass@gateway:1080" not in caplog.text
    assert "ClientError" in caplog.text


async def test_success_logs_never_contain_tokens(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    data = {
        "cloudaicompanionProject": PROJECT_ID,
        "models": {"gemini-3-pro": {}},
    }
    session = _FakeSession(
        responses=[_FakeResponse(status=200, data=_token_response()), _FakeResponse(status=200, data=data)]
    )
    _install_session(monkeypatch, session)

    tokens = await refresh_tokens(refresh_token=REFRESH_TOKEN, allow_direct_egress=True)
    await fetch_available_models(tokens.access_token, project=PROJECT_ID, allow_direct_egress=True)

    assert ACCESS_TOKEN not in caplog.text
    assert REFRESH_TOKEN not in caplog.text
    # The project id is not a credential and may appear in payloads, but the
    # tokens themselves must never reach a log line.


# -- routed path --------------------------------------------------------------


async def test_exchange_via_route() -> None:
    client = _FakeCodexClient(response=_codex_response(200, _token_response()))

    tokens = await exchange_authorization_code(
        code="auth-code-1", code_verifier="verifier-1", route=ROUTE, codex_client=cast(Any, client), now=NOW
    )

    assert len(client.calls) == 1
    assert client.calls[0]["method"] == "POST"
    assert client.calls[0]["url"] == ANTIGRAVITY_OAUTH_TOKEN_URL
    assert _form_body(client.calls[0])["grant_type"] == ["authorization_code"]
    assert client.closed == 0
    assert tokens.access_token == ACCESS_TOKEN


async def test_load_code_assist_via_route() -> None:
    data = {"cloudaicompanionProject": PROJECT_ID, "currentTier": {"id": "gk-pro"}}
    client = _FakeCodexClient(response=_codex_response(200, data))

    result = await load_code_assist(ACCESS_TOKEN, route=ROUTE, codex_client=cast(Any, client))

    assert client.calls[0]["method"] == "POST"
    assert client.calls[0]["json"] == {"metadata": {"ideType": "ANTIGRAVITY"}, "mode": "FULL_ELIGIBILITY_CHECK"}
    assert client.closed == 0
    assert result.project_id == PROJECT_ID


async def test_onboard_user_via_route_polls_with_the_same_client() -> None:
    client = _FakeCodexClient(
        responses=[_codex_response(200, _onboard_pending()), _codex_response(200, _onboard_done())]
    )

    project = await onboard_user(
        ACCESS_TOKEN, tier_id="free-tier", poll_interval_seconds=0, route=ROUTE, codex_client=cast(Any, client)
    )

    assert project == PROJECT_ID
    assert len(client.calls) == 2
    assert [call["method"] for call in client.calls] == ["POST", "GET"]
    assert client.calls[1]["url"] == f"{ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL}/v1internal/operations/onboard-1"
    assert client.closed == 0


async def test_route_error_response_maps_to_fixed_message() -> None:
    client = _FakeCodexClient(response=_codex_response(400, {"error": "invalid_grant", "error_description": "leak"}))

    with pytest.raises(AntigravityInvalidGrantError) as exc_info:
        await refresh_tokens(refresh_token=REFRESH_TOKEN, route=ROUTE, codex_client=cast(Any, client))
    assert exc_info.value.code == "invalid_grant"
    assert "leak" not in str(exc_info.value)


async def test_route_transport_error_maps_to_fixed_message() -> None:
    client = _FakeCodexClient(error=CodexTransportError("proxy credential leak"))

    with pytest.raises(AntigravityClientError) as exc_info:
        await fetch_quota_summary(ACCESS_TOKEN, project=PROJECT_ID, route=ROUTE, codex_client=cast(Any, client))
    assert exc_info.value.code == "transport_error"
    assert exc_info.value.message == ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE
    assert "leak" not in str(exc_info.value)


async def test_route_client_is_owned_and_closed_when_not_injected(monkeypatch: pytest.MonkeyPatch) -> None:
    constructed: list[_FakeCodexClient] = []

    def _owned_factory(_session: object) -> _FakeCodexClient:
        client = _FakeCodexClient(responses=[_codex_response(200, _onboard_done())])
        constructed.append(client)
        return client

    monkeypatch.setattr(antigravity_module, "CodexClient", _owned_factory)
    monkeypatch.setattr(antigravity_module, "create_codex_session", lambda: object())

    project = await onboard_user(ACCESS_TOKEN, tier_id="free-tier", poll_interval_seconds=0, route=ROUTE)

    assert project == PROJECT_ID
    assert constructed[0].closed == 1


# -- bounded reads ------------------------------------------------------------


async def test_oversized_direct_response_fails_as_invalid_response(monkeypatch: pytest.MonkeyPatch) -> None:
    oversized = b"x" * (ANTIGRAVITY_MAX_RESPONSE_BYTES + 1)
    session = _FakeSession(response=_FakeResponse(status=200, content=oversized))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await fetch_available_models(ACCESS_TOKEN, allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == "Antigravity response exceeded the response size limit"


async def test_oversized_routed_response_fails_as_invalid_response() -> None:
    oversized = b"x" * (ANTIGRAVITY_MAX_RESPONSE_BYTES + 1)
    client = _FakeCodexClient(response=SimpleNamespace(status_code=200, content=oversized))

    with pytest.raises(AntigravityClientError) as exc_info:
        await fetch_quota_summary(ACCESS_TOKEN, project=PROJECT_ID, route=ROUTE, codex_client=cast(Any, client))
    assert exc_info.value.code == "invalid_response"
    assert exc_info.value.message == "Antigravity response exceeded the response size limit"


async def test_non_json_cloudcode_payload_fails_as_invalid_response(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _FakeSession(response=_FakeResponse(status=200, content=b"<html>gateway error</html>"))
    _install_session(monkeypatch, session)

    with pytest.raises(AntigravityClientError) as exc_info:
        await load_code_assist(ACCESS_TOKEN, allow_direct_egress=True)
    assert exc_info.value.code == "invalid_response"
    assert "gateway" not in str(exc_info.value)


# -- eligibility verdict -------------------------------------------------------


async def _load_verdict(monkeypatch: pytest.MonkeyPatch, data: dict[str, Any]) -> Any:
    session = _FakeSession(response=_FakeResponse(status=200, data=data))
    _install_session(monkeypatch, session)
    return await load_code_assist(ACCESS_TOKEN, allow_direct_egress=True)


async def test_confirmed_verdict_requires_project_and_explicit_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    result = await _load_verdict(
        monkeypatch,
        {
            "cloudaicompanionProject": PROJECT_ID,
            "paidTier": {"id": "tier-pro"},
            "currentTier": {"id": "gk-pro"},
            "allowedTiers": [{"id": "tier-free"}],
        },
    )

    assert result.eligibility is AntigravityEligibilityVerdict.CONFIRMED
    assert result.denial_reason is None
    assert result.project_id == PROJECT_ID
    assert result.paid_tier == "tier-pro"
    # The eligibility tier follows the paidTier -> currentTier -> default
    # allowedTiers resolution the verdict used, never the fallback.
    assert result.eligibility_tier_id == "tier-pro"


async def test_confirmed_verdict_from_current_tier_and_from_default_allowed_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from_current = await _load_verdict(
        monkeypatch, {"cloudaicompanionProject": PROJECT_ID, "currentTier": {"id": "gk-pro"}}
    )
    assert from_current.eligibility is AntigravityEligibilityVerdict.CONFIRMED
    assert from_current.eligibility_tier_id == "gk-pro"

    from_allowed = await _load_verdict(
        monkeypatch,
        {
            "cloudaicompanionProject": PROJECT_ID,
            "allowedTiers": [{"id": "tier-pro"}, {"id": "free-tier", "isDefault": True}],
        },
    )
    assert from_allowed.eligibility is AntigravityEligibilityVerdict.CONFIRMED
    assert from_allowed.default_tier == "free-tier"
    # The default allowedTiers entry is the explicit tier evidence the
    # verdict used -- here that entry is free-tier itself, named by the
    # response rather than assumed by the fallback.
    assert from_allowed.eligibility_tier_id == "free-tier"


async def test_missing_project_verdict_when_tier_evidence_has_no_project(monkeypatch: pytest.MonkeyPatch) -> None:
    result = await _load_verdict(monkeypatch, {"currentTier": {"id": "gk-pro"}})

    assert result.eligibility is AntigravityEligibilityVerdict.MISSING_PROJECT
    assert result.denial_reason is None
    assert result.project_id is None
    # The named tier is exactly what an onboarding call may request.
    assert result.eligibility_tier_id == "gk-pro"


async def test_free_tier_fallback_is_not_eligibility_proof(monkeypatch: pytest.MonkeyPatch) -> None:
    # The response names no tier at all, so ``default_tier`` falls back to
    # ``free-tier`` -- but the verdict stays unknown: the fallback is a
    # resolution convenience, never evidence.
    result = await _load_verdict(monkeypatch, {"cloudaicompanionProject": PROJECT_ID})

    assert result.default_tier == ANTIGRAVITY_DEFAULT_TIER
    assert result.eligibility is AntigravityEligibilityVerdict.UNKNOWN
    assert result.denial_reason is None
    assert result.eligibility_tier_id is None


async def test_allowed_tiers_without_a_default_entry_is_not_eligibility_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = await _load_verdict(
        monkeypatch, {"cloudaicompanionProject": PROJECT_ID, "allowedTiers": [{"id": "free-tier"}]}
    )

    assert result.eligibility is AntigravityEligibilityVerdict.UNKNOWN


async def test_project_validation_error_is_ineligible(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("projectValidationError", "project_validation_error"):
        result = await _load_verdict(
            monkeypatch,
            {"cloudaicompanionProject": PROJECT_ID, "currentTier": {"id": "gk-pro"}, key: {"code": 3}},
        )
        assert result.eligibility is AntigravityEligibilityVerdict.INELIGIBLE
        assert result.denial_reason is None

    # An explicit null marker is absence, not a rejection.
    absent = await _load_verdict(
        monkeypatch,
        {"cloudaicompanionProject": PROJECT_ID, "currentTier": {"id": "gk-pro"}, "projectValidationError": None},
    )
    assert absent.eligibility is AntigravityEligibilityVerdict.CONFIRMED


async def test_ineligible_tiers_rejecting_this_account_are_ineligible(monkeypatch: pytest.MonkeyPatch) -> None:
    result = await _load_verdict(
        monkeypatch,
        {
            "cloudaicompanionProject": PROJECT_ID,
            "currentTier": {"id": "gk-pro"},
            "ineligibleTiers": [{"tierId": "other-tier", "reasonCode": "RESTRICTED_AGE"}, {"tierId": "gk-pro"}],
        },
    )

    assert result.eligibility is AntigravityEligibilityVerdict.INELIGIBLE
    assert result.denial_reason is None


async def test_verification_required_surfaces_as_ineligible_with_the_allowlisted_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = await _load_verdict(
        monkeypatch,
        {
            "cloudaicompanionProject": PROJECT_ID,
            "paidTier": {"id": "tier-pro"},
            "ineligibleTiers": [{"tierId": "tier-pro", "reasonCode": "VALIDATION_REQUIRED"}],
        },
    )

    assert result.eligibility is AntigravityEligibilityVerdict.INELIGIBLE
    assert result.denial_reason == "VALIDATION_REQUIRED"


async def test_snake_case_rejection_markers_are_understood(monkeypatch: pytest.MonkeyPatch) -> None:
    result = await _load_verdict(
        monkeypatch,
        {
            "cloudaicompanion_project": PROJECT_ID,
            "current_tier": {"id": "gk-pro"},
            "ineligible_tiers": [{"tier_id": "gk-pro", "reason_code": "VALIDATION_REQUIRED"}],
        },
    )

    assert result.eligibility is AntigravityEligibilityVerdict.INELIGIBLE
    assert result.denial_reason == "VALIDATION_REQUIRED"


async def test_rejection_of_another_tier_with_a_known_reason_is_ignorable(monkeypatch: pytest.MonkeyPatch) -> None:
    result = await _load_verdict(
        monkeypatch,
        {
            "cloudaicompanionProject": PROJECT_ID,
            "currentTier": {"id": "gk-pro"},
            "ineligibleTiers": [{"tierId": "tier-pro", "reasonCode": "DASHER_USER"}],
        },
    )

    assert result.eligibility is AntigravityEligibilityVerdict.CONFIRMED
    assert result.denial_reason is None


@pytest.mark.parametrize(
    ("block", "denial_reason"),
    [
        ("not-a-list", None),  # malformed block
        ([{"reasonCode": "DASHER_USER"}], "DASHER_USER"),  # rejection with no usable tier id
        ([{"tierId": "tier-pro", "reasonCode": "SOMETHING_NEW"}], None),  # unknown reason cannot be ignored
        ([{"tierId": "tier-pro", "reasonCode": 7}], None),  # malformed reason
    ],
)
async def test_uninterpretable_ineligible_tier_blocks_fail_closed(
    monkeypatch: pytest.MonkeyPatch, block: Any, denial_reason: str | None
) -> None:
    result = await _load_verdict(
        monkeypatch,
        {
            "cloudaicompanionProject": PROJECT_ID,
            "currentTier": {"id": "gk-pro"},
            "ineligibleTiers": block,
        },
    )

    assert result.eligibility is AntigravityEligibilityVerdict.INELIGIBLE
    assert result.denial_reason == denial_reason


async def test_empty_ineligible_tiers_block_is_not_a_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    # Upstream's validator loops the entries, so an empty block validates and
    # the login proceeds on the remaining evidence.
    result = await _load_verdict(
        monkeypatch,
        {
            "cloudaicompanionProject": PROJECT_ID,
            "currentTier": {"id": "gk-pro"},
            "ineligibleTiers": [],
        },
    )

    assert result.eligibility is AntigravityEligibilityVerdict.CONFIRMED
    assert result.denial_reason is None


async def test_ineligible_tiers_block_without_any_tier_evidence_is_ineligible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # With no resolvable tier to compare against, any present rejection block
    # rejects: upstream fails the login outright in this shape.
    result = await _load_verdict(
        monkeypatch,
        {"ineligibleTiers": [{"tierId": "tier-pro", "reasonCode": "INELIGIBLE_ACCOUNT"}]},
    )

    assert result.eligibility is AntigravityEligibilityVerdict.INELIGIBLE
    assert result.denial_reason == "INELIGIBLE_ACCOUNT"


# -- activation probe (client -> service seam) ---------------------------------


async def test_activation_probe_runs_catalog_only_on_a_confirmed_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.account_providers.antigravity_activation import (
        AntigravityActivationProbeOptions,
        probe_antigravity_account,
    )
    from app.modules.account_providers.repository import ProviderAccountCredentials

    session = _FakeSession(
        responses=[
            _FakeResponse(
                status=200,
                data={"cloudaicompanionProject": PROJECT_ID, "paidTier": {"id": "tier-pro"}},
            ),
            _FakeResponse(status=200, data={"models": {"gemini-3-pro": {}, "gemini-3-flash": {}}}),
        ]
    )
    _install_session(monkeypatch, session)

    evidence = await probe_antigravity_account(
        ProviderAccountCredentials(access_token=ACCESS_TOKEN, refresh_token=REFRESH_TOKEN, id_token=None),
        AntigravityActivationProbeOptions(allow_direct_egress=True),
    )

    assert evidence.verdict is AntigravityEligibilityVerdict.CONFIRMED
    assert evidence.denial_reason is None
    assert evidence.project_id == PROJECT_ID
    assert evidence.tier_id == "tier-pro"
    assert evidence.catalog_model_ids == ("gemini-3-flash", "gemini-3-pro")
    assert [call["url"] for call in session.calls] == [
        f"{ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL}{ANTIGRAVITY_LOAD_CODE_ASSIST_PATH}",
        f"{ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL}{ANTIGRAVITY_AVAILABLE_MODELS_PATH}",
    ]
    assert session.calls[1]["json"] == {"project": PROJECT_ID}


async def test_activation_probe_skips_catalog_and_quota_without_a_confirmed_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.account_providers.antigravity_activation import (
        AntigravityActivationProbeOptions,
        probe_antigravity_account,
    )
    from app.modules.account_providers.repository import ProviderAccountCredentials

    session = _FakeSession(response=_FakeResponse(status=200, data={"currentTier": {"id": "gk-pro"}}))
    _install_session(monkeypatch, session)

    evidence = await probe_antigravity_account(
        ProviderAccountCredentials(access_token=ACCESS_TOKEN, refresh_token=REFRESH_TOKEN, id_token=None),
        AntigravityActivationProbeOptions(allow_direct_egress=True, require_quota_probe=True),
    )

    assert evidence.verdict is AntigravityEligibilityVerdict.MISSING_PROJECT
    assert evidence.catalog_model_ids == ()
    assert evidence.tier_id == "gk-pro"
    assert len(session.calls) == 1


async def test_activation_probe_runs_quota_only_when_demanded(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.account_providers.antigravity_activation import (
        AntigravityActivationProbeOptions,
        probe_antigravity_account,
    )
    from app.modules.account_providers.repository import ProviderAccountCredentials

    confirmed = {"cloudaicompanionProject": PROJECT_ID, "currentTier": {"id": "gk-pro"}}
    without_quota = _FakeSession(
        responses=[
            _FakeResponse(status=200, data=confirmed),
            _FakeResponse(status=200, data={"models": {"gemini-3-pro": {}}}),
        ]
    )
    _install_session(monkeypatch, without_quota)
    evidence = await probe_antigravity_account(
        ProviderAccountCredentials(access_token=ACCESS_TOKEN, refresh_token=REFRESH_TOKEN, id_token=None),
        AntigravityActivationProbeOptions(allow_direct_egress=True),
    )
    assert evidence.catalog_model_ids == ("gemini-3-pro",)
    assert len(without_quota.calls) == 2

    with_quota = _FakeSession(
        responses=[
            _FakeResponse(status=200, data=confirmed),
            _FakeResponse(status=200, data={"models": {"gemini-3-pro": {}}}),
            _FakeResponse(
                status=200,
                data={"groups": [{"buckets": [{"modelId": "gemini-3-pro", "remainingFraction": 0.5}]}]},
            ),
        ]
    )
    _install_session(monkeypatch, with_quota)
    evidence = await probe_antigravity_account(
        ProviderAccountCredentials(access_token=ACCESS_TOKEN, refresh_token=REFRESH_TOKEN, id_token=None),
        AntigravityActivationProbeOptions(allow_direct_egress=True, require_quota_probe=True),
    )
    assert evidence.verdict is AntigravityEligibilityVerdict.CONFIRMED
    assert [call["url"] for call in with_quota.calls][-1] == (
        f"{ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL}{ANTIGRAVITY_QUOTA_SUMMARY_PATH}"
    )
    assert with_quota.calls[-1]["json"] == {"project": PROJECT_ID}
