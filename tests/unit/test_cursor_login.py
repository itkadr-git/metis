"""Fake-HTTP tests for the Cursor deep-control login handshake client."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import Any, cast

import aiohttp
import pytest

from app.core.clients.cursor import (
    CURSOR_LOGIN_BASE_URL,
    CURSOR_LOGIN_CLIENT_ID,
    CURSOR_OAUTH_CLIENT_ID,
    LOGIN_DEEP_CONTROL_PATH,
    LOGIN_POLL_PATH,
    LOGIN_POLL_REJECTED_MESSAGE,
    CursorClientError,
    build_login_deep_control_url,
    extract_cursor_account_claims,
    poll_login_session,
)

pytestmark = pytest.mark.unit

SECRET_VERIFIER = "unit_test_pkce_verifier_value"
REQUEST_UUID = "0f8e6d5c-1234-4321-abcd-000000000001"
SECRET_ACCESS_TOKEN = "unit_test_access_token_value"
SECRET_REFRESH_TOKEN = "unit_test_refresh_token_value"


def _jwt(payload: dict[str, Any]) -> str:
    head = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{head}.{body}.signature"


# ---------------------------------------------------------------------------
# Login URL construction
# ---------------------------------------------------------------------------


def test_login_url_carries_challenge_uuid_mode_and_cli_redirect() -> None:
    url = build_login_deep_control_url("challenge-value", REQUEST_UUID)
    assert url.startswith(f"{CURSOR_LOGIN_BASE_URL}{LOGIN_DEEP_CONTROL_PATH}?")
    assert "challenge=challenge-value" in url
    assert f"uuid={REQUEST_UUID}" in url
    assert "mode=login" in url
    assert "redirectTarget=cli" in url
    # The PKCE verifier never enters the URL: only the derived challenge does.
    assert SECRET_VERIFIER not in url


def test_login_url_accepts_an_explicit_base() -> None:
    url = build_login_deep_control_url("c", REQUEST_UUID, base_url="https://cursor.example.org/")
    assert url.startswith("https://cursor.example.org" + LOGIN_DEEP_CONTROL_PATH)


def test_login_url_refuses_empty_challenge_or_uuid() -> None:
    for challenge, uuid in ((" ", REQUEST_UUID), ("challenge-value", " ")):
        with pytest.raises(ValueError):
            build_login_deep_control_url(challenge, uuid)


# ---------------------------------------------------------------------------
# Account claims (unverified JWT decode)
# ---------------------------------------------------------------------------


def test_claims_extract_subject_email_name_and_expiry() -> None:
    claims = extract_cursor_account_claims(
        _jwt({"sub": "user_1", "email": "a@x.org", "name": "A", "exp": 1_900_000_000})
    )
    assert claims.subject == "user_1"
    assert claims.email == "a@x.org"
    assert claims.name == "A"
    assert claims.expires_at is not None


def test_claims_of_malformed_tokens_stay_empty() -> None:
    for token in ("", "not-a-jwt", "a.b.c", _jwt({"nope": 1}), _jwt({"sub": ""})):
        claims = extract_cursor_account_claims(token)
        if token == _jwt({"sub": ""}):
            assert claims.subject is None
        else:
            assert claims.subject is None
            assert claims.email is None


# ---------------------------------------------------------------------------
# Token-release poll
# ---------------------------------------------------------------------------


@dataclass
class _GetCall:
    url: str
    headers: dict[str, str]
    timeout: Any


class _FakeGetContext:
    def __init__(self, session: _FakeGetSession) -> None:
        self._session = session

    async def __aenter__(self):
        if self._session.error is not None:
            raise self._session.error
        assert self._session.response is not None
        return self._session.response

    async def __aexit__(self, *_exc: Any) -> bool:
        return False


class _FakeGetSession:
    """Fake aiohttp client session recording one GET shape per call."""

    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[_GetCall] = []

    def get(self, url: str, headers: dict[str, str] | None = None, timeout: Any = None) -> _FakeGetContext:
        self.calls.append(_GetCall(url=url, headers=dict(headers or {}), timeout=timeout))
        return _FakeGetContext(self)


class _FakeResponse:
    def __init__(self, status: int, body: bytes | str | dict[str, Any] = b"") -> None:
        self.status = status
        self.status_code = status
        self.headers: dict[str, str] = {}
        if isinstance(body, dict):
            body = json.dumps(body)
        self.content = body if isinstance(body, bytes) else body.encode("utf-8")

    async def read(self) -> bytes:
        return self.content

    async def text(self) -> str:
        return self.content.decode("utf-8")


def _poll_url_facts(call: _GetCall) -> None:
    assert call.url.startswith("https://api2.cursor.sh" + LOGIN_POLL_PATH + "?")
    assert f"uuid={REQUEST_UUID}" in call.url
    assert f"verifier={SECRET_VERIFIER}" in call.url


def _released_payload() -> dict[str, Any]:
    return {
        "accessToken": SECRET_ACCESS_TOKEN,
        "refreshToken": SECRET_REFRESH_TOKEN,
    }


async def test_poll_pending_on_404() -> None:
    session = _FakeGetSession(_FakeResponse(404, ""))
    outcome = await poll_login_session(
        REQUEST_UUID, SECRET_VERIFIER, session=cast(Any, session), allow_direct_egress=True
    )
    assert outcome.status == "pending"
    assert outcome.tokens is None
    _poll_url_facts(session.calls[0])


async def test_poll_rate_limited_on_429() -> None:
    session = _FakeGetSession(_FakeResponse(429, ""))
    outcome = await poll_login_session(
        REQUEST_UUID, SECRET_VERIFIER, session=cast(Any, session), allow_direct_egress=True
    )
    assert outcome.status == "rate_limited"


async def test_poll_success_releases_access_and_refresh_tokens() -> None:
    session = _FakeGetSession(_FakeResponse(200, _released_payload()))
    outcome = await poll_login_session(
        REQUEST_UUID, SECRET_VERIFIER, session=cast(Any, session), allow_direct_egress=True
    )
    assert outcome.status == "success"
    assert outcome.tokens is not None
    assert outcome.tokens.access_token == SECRET_ACCESS_TOKEN
    assert outcome.tokens.refresh_token == SECRET_REFRESH_TOKEN
    assert outcome.tokens.id_token is None


async def test_poll_success_carries_optional_id_token() -> None:
    payload = {**_released_payload(), "idToken": "unit-test-id-token"}
    session = _FakeGetSession(_FakeResponse(200, payload))
    outcome = await poll_login_session(
        REQUEST_UUID, SECRET_VERIFIER, session=cast(Any, session), allow_direct_egress=True
    )
    assert outcome.tokens is not None and outcome.tokens.id_token == "unit-test-id-token"


async def test_poll_missing_tokens_fail_as_invalid_response() -> None:
    for payload in (
        {"accessToken": SECRET_ACCESS_TOKEN},
        {"refreshToken": SECRET_REFRESH_TOKEN},
        {"accessToken": "", "refreshToken": SECRET_REFRESH_TOKEN},
        {},
    ):
        session = _FakeGetSession(_FakeResponse(200, payload))
        with pytest.raises(CursorClientError) as exc_info:
            await poll_login_session(
                REQUEST_UUID, SECRET_VERIFIER, session=cast(Any, session), allow_direct_egress=True
            )
        assert exc_info.value.code == "invalid_response"
        assert exc_info.value.status_code == 200


async def test_poll_definitive_rejections_carry_the_fixed_message() -> None:
    for status in (400, 401, 403, 410):
        session = _FakeGetSession(_FakeResponse(status, {"error": "upstream detail text"}))
        with pytest.raises(CursorClientError) as exc_info:
            await poll_login_session(
                REQUEST_UUID, SECRET_VERIFIER, session=cast(Any, session), allow_direct_egress=True
            )
        # Upstream error text is never carried; only the fixed safe message.
        assert exc_info.value.message == LOGIN_POLL_REJECTED_MESSAGE
        assert exc_info.value.status_code == status


async def test_poll_server_error_preserves_status_and_fixed_message() -> None:
    session = _FakeGetSession(_FakeResponse(503, ""))
    with pytest.raises(CursorClientError) as exc_info:
        await poll_login_session(REQUEST_UUID, SECRET_VERIFIER, session=cast(Any, session), allow_direct_egress=True)
    assert exc_info.value.code == "http_503"
    assert exc_info.value.message == LOGIN_POLL_REJECTED_MESSAGE


async def test_poll_transport_failure_is_fixed_and_credential_free() -> None:
    session = _FakeGetSession(error=aiohttp.ClientConnectionError("http://proxy:secret@host blew up"))
    with pytest.raises(CursorClientError) as exc_info:
        await poll_login_session(REQUEST_UUID, SECRET_VERIFIER, session=cast(Any, session), allow_direct_egress=True)
    assert exc_info.value.code == "transport_error"
    # The exception's own text (URL with embedded credentials) is never echoed.
    assert "secret@host" not in exc_info.value.message
    assert "blew up" not in exc_info.value.message


async def test_poll_without_egress_opt_in_is_refused() -> None:
    with pytest.raises(ValueError, match="allow_direct_egress"):
        await poll_login_session(REQUEST_UUID, SECRET_VERIFIER, session=cast(Any, _FakeGetSession(_FakeResponse(404))))


async def test_poll_refuses_empty_uuid_or_verifier() -> None:
    for uuid, verifier in ((REQUEST_UUID, " "), (" ", SECRET_VERIFIER)):
        with pytest.raises(ValueError):
            await poll_login_session(
                uuid,
                verifier,
                session=cast(Any, _FakeGetSession(_FakeResponse(404))),
                allow_direct_egress=True,
            )


async def test_poll_sends_json_accept_header() -> None:
    session = _FakeGetSession(_FakeResponse(404, ""))
    await poll_login_session(REQUEST_UUID, SECRET_VERIFIER, session=cast(Any, session), allow_direct_egress=True)
    assert session.calls[0].headers.get("Accept") == "application/json"


# The refresh grant for a deep-control login must present the client the
# the existing refresh_ide_token takes client_id, and the login keeps the
# established public Cursor application id used by that grant.
def test_login_refresh_uses_the_established_public_cursor_client() -> None:
    assert CURSOR_LOGIN_CLIENT_ID == CURSOR_OAUTH_CLIENT_ID
