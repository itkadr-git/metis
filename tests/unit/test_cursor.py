"""Fake-HTTP tests for the isolated Cursor auth/usage client."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, cast

import aiohttp
import pytest

from app.core.clients.cursor import (
    CURSOR_CONNECT_PROTOCOL_VERSION,
    CURSOR_MAX_RESPONSE_BYTES,
    CURSOR_OAUTH_CLIENT_ID,
    CURSOR_TIMEOUT_SECONDS,
    CURSOR_TRANSPORT_ERROR_MESSAGE,
    CursorClientError,
    exchange_user_api_key,
    fetch_current_period_usage,
    refresh_ide_token,
)

pytestmark = pytest.mark.unit

SECRET_API_KEY = "crsr_unit_test_secret_key_value"
SECRET_REFRESH_TOKEN = "unit_test_refresh_token_value"
SECRET_ACCESS_TOKEN = "unit_test_access_token_value"


class FakeResponse:
    """Duck-typed response shaped like the buffered route-transport one."""

    def __init__(
        self,
        status: int,
        body: bytes | str | dict[str, Any] = b"",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status = status
        self.status_code = status
        self.headers = headers or {}
        if isinstance(body, dict):
            body = json.dumps(body)
        self.content = body if isinstance(body, bytes) else body.encode("utf-8")

    async def read(self) -> bytes:
        return self.content

    async def text(self) -> str:
        return self.content.decode("utf-8")


@dataclass
class DirectCall:
    url: str
    headers: dict[str, str]
    json_body: Any
    timeout: Any


class _FakePostContext:
    def __init__(self, session: FakeSession) -> None:
        self._session = session

    async def __aenter__(self) -> FakeResponse:
        if self._session.error is not None:
            raise self._session.error
        assert self._session.response is not None
        return self._session.response

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


class FakeSession:
    """Fake aiohttp client session recording one POST shape per call."""

    def __init__(self, response: FakeResponse | None = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[DirectCall] = []

    def post(
        self, url: str, headers: dict[str, str] | None = None, json: Any = None, timeout: Any = None
    ) -> _FakePostContext:
        self.calls.append(DirectCall(url=url, headers=dict(headers or {}), json_body=json, timeout=timeout))
        return _FakePostContext(self)


@dataclass
class CodexCall:
    method: str
    url: str
    kwargs: dict[str, Any] = field(default_factory=dict)


class FakeCodexClient:
    """Fake CodexClient recording routed requests; caller-owned (never closed)."""

    def __init__(self, response: FakeResponse) -> None:
        self._response = response
        self.calls: list[CodexCall] = []
        self.close_count = 0

    async def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append(CodexCall(method=method, url=url, kwargs=kwargs))
        return self._response

    async def close(self) -> None:
        self.close_count += 1


def _documented_usage_payload() -> dict[str, Any]:
    return {
        "billingCycleStart": "1768399334000",
        "billingCycleEnd": "1771077734000",
        "planUsage": {
            "totalSpend": 23222,
            "includedSpend": 23222,
            "bonusSpend": 0,
            "remaining": 16778,
            "limit": 40000,
            "remainingBonus": False,
            "bonusTooltip": "unused",
            "autoPercentUsed": 0,
            "apiPercentUsed": 46.444,
            "totalPercentUsed": 15.48,
        },
        "spendLimitUsage": {
            "totalSpend": 0,
            "pooledLimit": 50000,
            "pooledUsed": 0,
            "pooledRemaining": 50000,
            "individualLimit": 10000,
            "individualUsed": 0,
            "individualRemaining": 10000,
            "limitType": "user",
        },
        "displayThreshold": 200,
        "enabled": True,
        "displayMessage": "You've used 46% of your usage limit",
    }


# ---------------------------------------------------------------------------
# API key exchange
# ---------------------------------------------------------------------------


async def test_exchange_posts_bearer_key_and_connect_envelope() -> None:
    session = FakeSession(FakeResponse(200, b'{"accessToken": "eyJunit.token.value"}'))

    result = await exchange_user_api_key(SECRET_API_KEY, session=cast(Any, session), allow_direct_egress=True)

    assert result.access_token == "eyJunit.token.value"
    assert len(session.calls) == 1
    call = session.calls[0]
    assert call.url == "https://api2.cursor.sh/auth/exchange_user_api_key"
    assert call.headers["Authorization"] == f"Bearer {SECRET_API_KEY}"
    assert call.headers["Content-Type"] == "application/json"
    assert call.headers["Connect-Protocol-Version"] == CURSOR_CONNECT_PROTOCOL_VERSION
    assert call.json_body == {}
    assert isinstance(call.timeout, aiohttp.ClientTimeout)
    assert call.timeout.total == CURSOR_TIMEOUT_SECONDS


async def test_exchange_normalizes_custom_base_url() -> None:
    session = FakeSession(FakeResponse(200, b'{"accessToken": "t"}'))

    await exchange_user_api_key(
        SECRET_API_KEY, base_url="https://mirror.test/", session=cast(Any, session), allow_direct_egress=True
    )

    assert session.calls[0].url == "https://mirror.test/auth/exchange_user_api_key"


async def test_exchange_known_connect_code_keeps_typed_code_and_fixed_message(caplog: pytest.LogCaptureFixture) -> None:
    payload = {"code": "unauthenticated", "message": f"invalid api key {SECRET_API_KEY}"}
    session = FakeSession(FakeResponse(401, payload))
    with caplog.at_level(logging.WARNING, logger="app.core.clients.cursor"):
        with pytest.raises(CursorClientError) as excinfo:
            await exchange_user_api_key(SECRET_API_KEY, session=cast(Any, session), allow_direct_egress=True)

    assert excinfo.value.status_code == 401
    assert excinfo.value.code == "unauthenticated"
    assert excinfo.value.message == "Cursor API key exchange failed (401)"
    assert SECRET_API_KEY not in str(excinfo.value)
    assert SECRET_API_KEY not in caplog.text


async def test_exchange_echoed_credential_in_code_and_message_is_dropped(caplog: pytest.LogCaptureFixture) -> None:
    payload = {"code": SECRET_API_KEY, "message": SECRET_API_KEY}
    session = FakeSession(FakeResponse(403, payload))
    with caplog.at_level(logging.WARNING, logger="app.core.clients.cursor"):
        with pytest.raises(CursorClientError) as excinfo:
            await exchange_user_api_key(SECRET_API_KEY, session=cast(Any, session), allow_direct_egress=True)

    assert excinfo.value.status_code == 403
    assert excinfo.value.code == "http_403"
    assert excinfo.value.message == "Cursor API key exchange failed (403)"
    assert SECRET_API_KEY not in str(excinfo.value)
    assert SECRET_API_KEY not in caplog.text


async def test_exchange_non_json_error_body_echoing_the_key_stays_credential_free(
    caplog: pytest.LogCaptureFixture,
) -> None:
    session = FakeSession(FakeResponse(502, f"<html>bad key {SECRET_API_KEY}</html>"))
    with caplog.at_level(logging.WARNING, logger="app.core.clients.cursor"):
        with pytest.raises(CursorClientError) as excinfo:
            await exchange_user_api_key(SECRET_API_KEY, session=cast(Any, session), allow_direct_egress=True)

    assert excinfo.value.status_code == 502
    assert excinfo.value.code == "http_502"
    assert excinfo.value.message == "Cursor API key exchange failed (502)"
    assert SECRET_API_KEY not in str(excinfo.value)
    assert SECRET_API_KEY not in caplog.text


async def test_exchange_rejects_missing_access_token() -> None:
    session = FakeSession(FakeResponse(200, b'{"accessToken": 42}'))

    with pytest.raises(CursorClientError) as excinfo:
        await exchange_user_api_key(SECRET_API_KEY, session=cast(Any, session), allow_direct_egress=True)

    assert excinfo.value.code == "invalid_response"
    assert "accessToken" in excinfo.value.message


async def test_exchange_via_route_uses_supplied_codex_client_without_closing_it() -> None:
    codex_client = FakeCodexClient(FakeResponse(200, b'{"accessToken": "routed-token"}'))
    route: Any = object()  # opaque stand-in: only checked for None by the policy

    result = await exchange_user_api_key(
        SECRET_API_KEY,
        route=route,
        codex_client=cast(Any, codex_client),
    )

    assert result.access_token == "routed-token"
    assert len(codex_client.calls) == 1
    call = codex_client.calls[0]
    assert call.method == "POST"
    assert call.url == "https://api2.cursor.sh/auth/exchange_user_api_key"
    assert call.kwargs["route"] is route
    assert call.kwargs["json"] == {}
    assert call.kwargs["headers"]["Authorization"] == f"Bearer {SECRET_API_KEY}"
    assert call.kwargs["headers"]["Connect-Protocol-Version"] == CURSOR_CONNECT_PROTOCOL_VERSION
    assert codex_client.close_count == 0


# ---------------------------------------------------------------------------
# IDE token refresh
# ---------------------------------------------------------------------------


async def test_refresh_posts_refresh_grant_without_authorization_header() -> None:
    session = FakeSession(
        FakeResponse(200, b'{"access_token": "new-token", "id_token": "id-token", "shouldLogout": false}')
    )

    result = await refresh_ide_token(SECRET_REFRESH_TOKEN, session=cast(Any, session), allow_direct_egress=True)

    assert result.access_token == "new-token"
    assert result.id_token == "id-token"
    assert result.should_logout is False
    call = session.calls[0]
    assert call.url == "https://api2.cursor.sh/oauth/token"
    assert "Authorization" not in call.headers
    assert call.headers["Content-Type"] == "application/json"
    assert call.json_body == {
        "grant_type": "refresh_token",
        "client_id": CURSOR_OAUTH_CLIENT_ID,
        "refresh_token": SECRET_REFRESH_TOKEN,
    }


async def test_refresh_accepts_custom_client_id() -> None:
    session = FakeSession(FakeResponse(200, b'{"access_token": "new"}'))

    await refresh_ide_token(
        SECRET_REFRESH_TOKEN, client_id="custom_client", session=cast(Any, session), allow_direct_egress=True
    )

    assert session.calls[0].json_body["client_id"] == "custom_client"


async def test_refresh_reports_should_logout_without_raising() -> None:
    session = FakeSession(FakeResponse(200, b'{"access_token": "", "id_token": "", "shouldLogout": true}'))

    result = await refresh_ide_token(SECRET_REFRESH_TOKEN, session=cast(Any, session), allow_direct_egress=True)

    assert result.should_logout is True
    assert result.access_token == ""
    assert result.id_token == ""


async def test_refresh_requires_access_token_when_staying_logged_in() -> None:
    session = FakeSession(FakeResponse(200, b'{"id_token": "id", "shouldLogout": false}'))

    with pytest.raises(CursorClientError) as excinfo:
        await refresh_ide_token(SECRET_REFRESH_TOKEN, session=cast(Any, session), allow_direct_egress=True)

    assert excinfo.value.code == "invalid_response"
    assert "access_token" in excinfo.value.message


async def test_refresh_oauth_error_keeps_typed_code_and_fixed_message(caplog: pytest.LogCaptureFixture) -> None:
    payload = {"error": "invalid_grant", "error_description": f"token {SECRET_REFRESH_TOKEN} expired"}
    session = FakeSession(FakeResponse(400, payload))
    with caplog.at_level(logging.WARNING, logger="app.core.clients.cursor"):
        with pytest.raises(CursorClientError) as excinfo:
            await refresh_ide_token(SECRET_REFRESH_TOKEN, session=cast(Any, session), allow_direct_egress=True)

    assert excinfo.value.status_code == 400
    assert excinfo.value.code == "invalid_grant"
    assert excinfo.value.message == "Cursor token refresh failed (400)"
    assert SECRET_REFRESH_TOKEN not in str(excinfo.value)
    assert SECRET_REFRESH_TOKEN not in caplog.text


async def test_refresh_transport_failure_is_fixed_and_credential_free(caplog: pytest.LogCaptureFixture) -> None:
    session = FakeSession(error=aiohttp.ClientConnectionError("peek https://user:pass@proxy.example:1080/oauth"))
    with caplog.at_level(logging.WARNING, logger="app.core.clients.cursor"):
        with pytest.raises(CursorClientError) as excinfo:
            await refresh_ide_token(SECRET_REFRESH_TOKEN, session=cast(Any, session), allow_direct_egress=True)

    assert excinfo.value.code == "transport_error"
    assert excinfo.value.message == CURSOR_TRANSPORT_ERROR_MESSAGE
    assert excinfo.value.__cause__ is None
    assert SECRET_REFRESH_TOKEN not in str(excinfo.value)
    assert SECRET_REFRESH_TOKEN not in caplog.text
    assert "proxy.example" not in caplog.text
    assert "peek" not in caplog.text


# ---------------------------------------------------------------------------
# Current period usage
# ---------------------------------------------------------------------------


async def test_usage_sends_connect_json_bearer_request() -> None:
    session = FakeSession(FakeResponse(200, b'{"planUsage": {}}'))

    await fetch_current_period_usage(SECRET_ACCESS_TOKEN, session=cast(Any, session), allow_direct_egress=True)

    call = session.calls[0]
    assert call.url == "https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage"
    assert call.headers["Authorization"] == f"Bearer {SECRET_ACCESS_TOKEN}"
    assert call.headers["Content-Type"] == "application/json"
    assert call.headers["Connect-Protocol-Version"] == CURSOR_CONNECT_PROTOCOL_VERSION
    assert call.json_body == {}
    assert SECRET_ACCESS_TOKEN not in json.dumps(call.json_body)


async def test_usage_parses_documented_payload() -> None:
    session = FakeSession(FakeResponse(200, _documented_usage_payload()))

    snapshot = await fetch_current_period_usage(
        SECRET_ACCESS_TOKEN, session=cast(Any, session), allow_direct_egress=True
    )

    assert snapshot.billing_cycle_start_ms == 1768399334000
    assert snapshot.billing_cycle_end_ms == 1771077734000
    plan = snapshot.plan_usage
    assert isinstance(plan.total_spend_cents, int) and not isinstance(plan.total_spend_cents, bool)
    assert plan.total_spend_cents == 23222
    assert plan.included_spend_cents == 23222
    assert plan.bonus_spend_cents == 0
    assert plan.remaining_cents == 16778
    assert plan.limit_cents == 40000
    assert plan.auto_percent_used == 0.0
    assert plan.api_percent_used == pytest.approx(46.444)
    assert plan.total_percent_used == pytest.approx(15.48)
    assert snapshot.spend_limit_usage is not None
    assert snapshot.spend_limit_usage.pooled_limit_cents == 50000
    assert snapshot.spend_limit_usage.individual_remaining_cents == 10000
    assert snapshot.spend_limit_usage.limit_type == "user"
    assert snapshot.enabled is True
    assert snapshot.display_message == "You've used 46% of your usage limit"


async def test_usage_parses_numeric_epoch_and_ignores_unknown_fields() -> None:
    payload = _documented_usage_payload()
    payload["billingCycleStart"] = 1768399334000
    payload["unknownFutureField"] = {"nested": True}
    session = FakeSession(FakeResponse(200, payload))

    snapshot = await fetch_current_period_usage(
        SECRET_ACCESS_TOKEN, session=cast(Any, session), allow_direct_egress=True
    )

    assert snapshot.billing_cycle_start_ms == 1768399334000
    assert snapshot.plan_usage.limit_cents == 40000


async def test_usage_missing_plan_usage_fails_closed() -> None:
    session = FakeSession(FakeResponse(200, b'{"enabled": true}'))

    with pytest.raises(CursorClientError) as excinfo:
        await fetch_current_period_usage(SECRET_ACCESS_TOKEN, session=cast(Any, session), allow_direct_egress=True)

    assert excinfo.value.code == "invalid_response"
    assert "planUsage" in excinfo.value.message


async def test_usage_malformed_plan_usage_fails_closed() -> None:
    session = FakeSession(FakeResponse(200, b'{"planUsage": {"totalSpend": "not-a-number"}}'))

    with pytest.raises(CursorClientError) as excinfo:
        await fetch_current_period_usage(SECRET_ACCESS_TOKEN, session=cast(Any, session), allow_direct_egress=True)

    assert excinfo.value.code == "invalid_response"
    assert excinfo.value.message == "Cursor usage payload invalid"


async def test_usage_connect_error_keeps_typed_code_and_fixed_message(caplog: pytest.LogCaptureFixture) -> None:
    payload = {"code": "resource_exhausted", "message": f"slow down {SECRET_ACCESS_TOKEN}"}
    session = FakeSession(FakeResponse(429, payload))
    with caplog.at_level(logging.WARNING, logger="app.core.clients.cursor"):
        with pytest.raises(CursorClientError) as excinfo:
            await fetch_current_period_usage(SECRET_ACCESS_TOKEN, session=cast(Any, session), allow_direct_egress=True)

    assert excinfo.value.status_code == 429
    assert excinfo.value.code == "resource_exhausted"
    assert excinfo.value.message == "Cursor usage fetch failed (429)"
    assert SECRET_ACCESS_TOKEN not in str(excinfo.value)
    assert SECRET_ACCESS_TOKEN not in caplog.text


async def test_usage_oversized_body_fails_as_invalid_response() -> None:
    oversized = b"0" * (CURSOR_MAX_RESPONSE_BYTES + 1)
    session = FakeSession(FakeResponse(200, oversized))

    with pytest.raises(CursorClientError) as excinfo:
        await fetch_current_period_usage(SECRET_ACCESS_TOKEN, session=cast(Any, session), allow_direct_egress=True)

    assert excinfo.value.code == "invalid_response"
    assert "size limit" in excinfo.value.message
    assert excinfo.value.status_code == 200


# ---------------------------------------------------------------------------
# Egress policy
# ---------------------------------------------------------------------------


async def test_exchange_fails_closed_without_route_or_direct_opt_in() -> None:
    session = FakeSession(FakeResponse(200, b'{"accessToken": "t"}'))
    with pytest.raises(ValueError, match="allow_direct_egress=True"):
        await exchange_user_api_key(SECRET_API_KEY, session=cast(Any, session))
    assert session.calls == []


async def test_refresh_fails_closed_without_route_or_direct_opt_in() -> None:
    session = FakeSession(FakeResponse(200, b'{"access_token": "t"}'))
    with pytest.raises(ValueError, match="allow_direct_egress=True"):
        await refresh_ide_token(SECRET_REFRESH_TOKEN, session=cast(Any, session))
    assert session.calls == []


async def test_usage_fails_closed_without_route_or_direct_opt_in() -> None:
    session = FakeSession(FakeResponse(200, b'{"planUsage": {}}'))
    with pytest.raises(ValueError, match="allow_direct_egress=True"):
        await fetch_current_period_usage(SECRET_ACCESS_TOKEN, session=cast(Any, session))
    assert session.calls == []
