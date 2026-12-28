from __future__ import annotations

import json
import logging
import traceback
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from pydantic import ValidationError

from app.core.clients import codex, cursor
from app.core.clients.codex import CodexClient
from app.core.upstream_proxy import ResolvedProxyEndpoint, ResolvedUpstreamRoute

pytestmark = pytest.mark.unit


class FakeResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self.body = body
        self.bytes_read = 0
        self.content = self
        self.released = False

    async def read(self, size: int) -> bytes:
        chunk = self.body[self.bytes_read : self.bytes_read + min(size, 4000)]
        self.bytes_read += len(chunk)
        return chunk

    def at_eof(self) -> bool:
        return self.bytes_read == len(self.body)

    async def __aenter__(self) -> FakeResponse:
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.release()

    def release(self) -> None:
        self.released = True


def _json_response(body: object, status: int = 200) -> FakeResponse:
    return FakeResponse(status, json.dumps(body).encode())


def _session(response: FakeResponse) -> Mock:
    return Mock(spec=aiohttp.ClientSession, post=Mock(return_value=response))


async def test_personal_owner_is_read_from_cursor_public_api() -> None:
    response = _json_response({"userId": 42, "userEmail": "owner@example.org", "apiKeyName": "private"})
    session = Mock(spec=aiohttp.ClientSession, get=Mock(return_value=response))
    with pytest.raises(ValueError, match="requires allow_direct_egress=True"):
        await cursor.fetch_user(api_key="personal-key", session=session)
    session.get.assert_not_called()
    user = await cursor.fetch_user(api_key="personal-key", session=session, allow_direct_egress=True)
    assert user == cursor.CursorUser(42, "owner@example.org")
    assert "private" not in repr(user) and "@example.org" not in repr(user)
    session.get.assert_called_once()
    assert session.get.call_args.args == ("https://api.cursor.com/v1/me",)
    options = session.get.call_args.kwargs
    assert options["allow_redirects"] is False and "json" not in options
    assert options["headers"] == {"Accept": "application/json", "Authorization": "Bearer personal-key"}
    assert response.released


@pytest.mark.parametrize("value", [None, "42", False, True, 0, -1, 0.1, 9_007_199_254_740_992])
async def test_personal_owner_requires_strict_numeric_user_id(value: object) -> None:
    body = {"userEmail": "owner@example.org", "apiKeyName": "private"}
    response = _json_response(body if value is None else {**body, "userId": value})
    session = Mock(spec=aiohttp.ClientSession, get=Mock(return_value=response))
    with pytest.raises(cursor.CursorClientError) as exc:
        await cursor.fetch_user(api_key="personal-key", session=session, allow_direct_egress=True)
    assert exc.value.code == "cursor_user_identity_required"
    assert "private" not in str(exc.value) and "personal-key" not in str(exc.value)


@pytest.mark.parametrize("status", [302, 401, 403, 429, 503])
async def test_cursor_identity_refusals_do_not_echo_or_replay(status: int, caplog: pytest.LogCaptureFixture) -> None:
    response = _json_response({"message": "personal-key", "code": "personal-key"}, status)
    session = Mock(spec=aiohttp.ClientSession, get=Mock(return_value=response))
    with pytest.raises(cursor.CursorClientError) as exc:
        await cursor.fetch_user(api_key="personal-key", session=session, allow_direct_egress=True)
    assert exc.value.status_code == status
    assert "personal-key" not in str(exc.value) + caplog.text
    session.get.assert_called_once()
    assert not session.get.call_args.kwargs["allow_redirects"]
    assert response.released


@pytest.mark.parametrize("email", [None, "bad", "x\n@example.org", "personal-key@example.org", "x" * 321 + "@a.b"])
async def test_cursor_owner_uses_routed_client_and_filters_untrusted_display_email(email: str | None) -> None:
    route = ResolvedUpstreamRoute("proxy", "pool", ResolvedProxyEndpoint("first", "http", "proxy.test", 8080))
    response = _json_response({"userId": 81, "userEmail": email})
    client = Mock(spec=CodexClient, request=AsyncMock(return_value=response))
    result = await cursor.fetch_user(api_key="personal-key", route=route, codex_client=client)
    assert result == cursor.CursorUser(81, None)
    request = client.request.await_args
    assert request.args == ("GET", "https://api.cursor.com/v1/me")
    assert request.kwargs["route"] == route and "json" not in request.kwargs
    assert request.kwargs["allow_redirects"] is False
    assert response.released


async def test_cursor_catalog_returns_only_eligible_base_ids_and_uses_personal_get() -> None:
    secret = "personal-key"
    max_variant = {"params": [], "displayName": secret, "isMaxMode": True}
    standard_variant = {"params": [{"id": "reasoning", "value": "high"}], "displayName": "variant-only"}
    response = _json_response(
        {
            "items": [
                {
                    "id": "Model.v2_fast-1",
                    "displayName": secret,
                    "description": secret,
                    "aliases": [secret, "alias-only"],
                    "variants": [{**standard_variant, "isDefault": True}, max_variant],
                },
                {"id": "max-only", "variants": [max_variant]},
                {"id": "default-max", "variants": [standard_variant, {**max_variant, "isDefault": True}]},
                {"id": "no-declared-default", "variants": [max_variant, standard_variant]},
                {"id": "a", "variants": []},
                {"id": "z" * 248},
            ]
        }
    )
    session = Mock(spec=aiohttp.ClientSession, get=Mock(return_value=response))
    result = await cursor.list_cursor_models(api_key=secret, session=session, allow_direct_egress=True)

    assert result == ("Model.v2_fast-1", "no-declared-default", "a", "z" * 248)
    session.get.assert_called_once()
    session.post.assert_not_called()
    assert session.get.call_args.args == ("https://api.cursor.com/v1/models",)
    options = session.get.call_args.kwargs
    assert options["allow_redirects"] is False and options["raise_for_status"] is False
    assert "json" not in options and options["timeout"].total == 30
    assert options["headers"] == {"Accept": "application/json", "Authorization": f"Bearer {secret}"}
    assert response.released


async def test_cursor_catalog_requires_egress_opt_in() -> None:
    session = Mock(spec=aiohttp.ClientSession)
    with pytest.raises(cursor.CursorClientError, match="requires allow_direct_egress=True") as exc:
        await cursor.list_cursor_models(api_key="personal-key", session=session)
    assert exc.value.code == "egress_not_allowed"
    session.get.assert_not_called()


@pytest.mark.parametrize("status", [200, 307])
async def test_cursor_catalog_routed_get_disables_redirect_and_fallback(status: int) -> None:
    primary = ResolvedProxyEndpoint("first", "http", "first.test", 8080)
    fallback = ResolvedProxyEndpoint("second", "http", "second.test", 8080)
    route = ResolvedUpstreamRoute("proxy", "pool", primary, (fallback,))
    response = _json_response({"items": [{"id": "base"}]}, status)
    client = Mock(spec=CodexClient, request=AsyncMock(return_value=response))
    session = Mock(spec=aiohttp.ClientSession)
    if status == 200:
        assert await cursor.list_cursor_models(
            api_key="personal-key", route=route, codex_client=client, session=session
        ) == ("base",)
    else:
        with pytest.raises(cursor.CursorClientError) as exc:
            await cursor.list_cursor_models(api_key="personal-key", route=route, codex_client=client, session=session)
        assert exc.value.code == "http_307"
    client.request.assert_awaited_once()
    request = client.request.await_args
    assert request.args == ("GET", "https://api.cursor.com/v1/models")
    assert request.kwargs["route"] == ResolvedUpstreamRoute("proxy", "pool", primary)
    assert request.kwargs["allow_redirects"] is False and request.kwargs["buffer_response"] is False
    assert request.kwargs["headers"]["Authorization"] == "Bearer personal-key"
    assert "json" not in request.kwargs
    session.get.assert_not_called()
    assert response.released


@pytest.mark.parametrize("status", [302, 401, 403, 429, 503])
async def test_cursor_catalog_http_errors_hide_provider_text(status: int, caplog: pytest.LogCaptureFixture) -> None:
    secret, provider_message = "personal-key", "private provider text"
    response = _json_response({"code": secret, "message": provider_message}, status)
    session = Mock(spec=aiohttp.ClientSession, get=Mock(return_value=response))
    with pytest.raises(cursor.CursorClientError) as exc:
        await cursor.list_cursor_models(api_key=secret, session=session, allow_direct_egress=True)
    assert exc.value.code == f"http_{status}" and exc.value.status_code == status
    output = caplog.text + repr(exc.value) + "".join(traceback.format_exception(exc.value))
    assert secret not in output and provider_message not in output
    session.get.assert_called_once()
    assert session.get.call_args.kwargs["allow_redirects"] is False
    assert response.released


async def test_cursor_catalog_transport_error_hides_provider_text(caplog: pytest.LogCaptureFixture) -> None:
    secret = "personal-key"
    session = Mock(spec=aiohttp.ClientSession, get=Mock(side_effect=aiohttp.ClientConnectionError(secret)))
    with pytest.raises(cursor.CursorClientError) as exc:
        await cursor.list_cursor_models(api_key=secret, session=session, allow_direct_egress=True)
    assert exc.value.code == "transport_error" and exc.value.status_code is None
    assert secret not in caplog.text + "".join(traceback.format_exception(exc.value))
    session.get.assert_called_once()


@pytest.mark.parametrize("body", [b"not JSON", b"[]", b"{}", b'{"items":{}}', b'{"items":[]}'])
async def test_cursor_catalog_rejects_malformed_envelopes(body: bytes) -> None:
    response = FakeResponse(200, body)
    session = Mock(spec=aiohttp.ClientSession, get=Mock(return_value=response))
    with pytest.raises(cursor.CursorClientError) as exc:
        await cursor.list_cursor_models(api_key="personal-key", session=session, allow_direct_egress=True)
    assert exc.value.code == "invalid_response"
    assert response.released


@pytest.mark.parametrize(
    "bad_item",
    [
        None,
        {},
        {"id": True},
        {"id": ""},
        {"id": " base "},
        {"id": "cursor/base"},
        {"id": "a/other"},
        {"id": ".a"},
        {"id": "a-"},
        {"id": "а"},
        {"id": "a" * 249},
        {"id": "good", "variants": None},
        {"id": "good", "variants": [None]},
        {"id": "good", "variants": [{"isMaxMode": "false"}]},
        {"id": "good", "variants": [{"isDefault": 1}]},
        {"id": "existing", "variants": [{"isMaxMode": True}]},
        {"id": "echo-PERSONAL-KEY"},
    ],
)
async def test_cursor_catalog_rejects_bad_entries_without_partial_inventory(
    bad_item: object, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "personal-key"
    response = _json_response({"items": [{"id": "existing"}, bad_item]})
    session = Mock(spec=aiohttp.ClientSession, get=Mock(return_value=response))
    with pytest.raises(cursor.CursorClientError) as exc:
        await cursor.list_cursor_models(api_key=secret, session=session, allow_direct_egress=True)
    assert exc.value.code == "invalid_response" and exc.value.status_code == 200
    output = caplog.text + repr(exc.value) + "".join(traceback.format_exception(exc.value))
    assert secret not in output.lower() and "existing" not in output
    assert response.released


async def test_cursor_catalog_rejects_all_max_inventory() -> None:
    response = _json_response({"items": [{"id": "base", "variants": [{"isMaxMode": True}]}]})
    session = Mock(spec=aiohttp.ClientSession, get=Mock(return_value=response))
    with pytest.raises(cursor.CursorClientError, match="no eligible IDs") as exc:
        await cursor.list_cursor_models(api_key="personal-key", session=session, allow_direct_egress=True)
    assert exc.value.code == "invalid_response"
    assert response.released


@pytest.mark.parametrize("count", [512, 513])
async def test_cursor_catalog_item_limit(count: int) -> None:
    ids = tuple(f"model-{i}" for i in range(count))
    response = _json_response({"items": [{"id": model_id} for model_id in ids]})
    session = Mock(spec=aiohttp.ClientSession, get=Mock(return_value=response))
    if count == 512:
        assert await cursor.list_cursor_models(api_key="personal-key", session=session, allow_direct_egress=True) == ids
    else:
        with pytest.raises(cursor.CursorClientError) as exc:
            await cursor.list_cursor_models(api_key="personal-key", session=session, allow_direct_egress=True)
        assert exc.value.code == "invalid_response"
    assert response.released


@pytest.mark.parametrize("extra", [b"", b" "])
async def test_cursor_catalog_byte_limit_is_separate_and_stops_at_overflow(extra: bytes) -> None:
    limit = 256 * 1024
    body = b'{"items":[{"id":"base"}]}'.ljust(limit) + extra
    response = FakeResponse(200, body)
    session = Mock(spec=aiohttp.ClientSession, get=Mock(return_value=response))
    if extra:
        with pytest.raises(cursor.CursorClientError, match="size limit") as exc:
            await cursor.list_cursor_models(api_key="personal-key", session=session, allow_direct_egress=True)
        assert exc.value.code == "invalid_response"
    else:
        result = await cursor.list_cursor_models(api_key="personal-key", session=session, allow_direct_egress=True)
        assert result == ("base",)
    assert response.bytes_read == limit + len(extra)
    assert response.released


async def test_exchange_uses_shared_session_and_connect_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    response = _json_response({"accessToken": "access"})
    session = _session(response)
    lease = Mock()

    @asynccontextmanager
    async def fake_lease(supplied: aiohttp.ClientSession | None) -> AsyncGenerator[aiohttp.ClientSession]:
        lease(supplied)
        yield cast(aiohttp.ClientSession, session)

    monkeypatch.setattr(cursor, "lease_http_session", fake_lease)
    result = await cursor.exchange_user_api_key(api_key="crsr_test", allow_direct_egress=True)

    assert result == cursor.CursorExchangeResult(access_token="access")
    assert "access" not in repr(result).removeprefix("CursorExchangeResult")
    with pytest.raises(FrozenInstanceError):
        setattr(result, "access_token", "updated")
    lease.assert_called_once_with(None)
    session.post.assert_called_once()
    assert session.post.call_args.args == ("https://api2.cursor.sh/auth/exchange_user_api_key",)
    kwargs = session.post.call_args.kwargs
    assert kwargs["json"] == {}
    assert kwargs["headers"] == {
        "Authorization": "Bearer crsr_test",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Connect-Protocol-Version": "1",
    }
    assert kwargs["allow_redirects"] is False
    assert response.released


async def test_exchange_normalizes_base_url_and_reuses_routed_client() -> None:
    route = ResolvedUpstreamRoute("proxy", "pool", ResolvedProxyEndpoint("first", "http", "proxy.test", 8080))
    response = _json_response({"accessToken": "access"})
    client = Mock(spec=CodexClient, request=AsyncMock(return_value=response))
    direct = Mock(spec=aiohttp.ClientSession)
    result = await cursor.exchange_user_api_key(
        api_key="crsr_test",
        base_url="https://cursor.test/prefix///",
        route=route,
        session=direct,
        codex_client=client,
    )

    assert result.access_token == "access"
    client.request.assert_awaited_once()
    assert client.request.call_args.args == ("POST", "https://cursor.test/prefix/auth/exchange_user_api_key")
    kwargs = client.request.call_args.kwargs
    assert kwargs["route"] == route
    assert kwargs["buffer_response"] is False
    assert kwargs["allow_redirects"] is False
    assert kwargs["headers"]["Authorization"] == "Bearer crsr_test"
    assert kwargs["headers"]["Connect-Protocol-Version"] == "1"
    assert kwargs["json"] == {}
    client.close.assert_not_called()
    direct.post.assert_not_called()
    assert response.released


async def test_routed_post_does_not_fall_back_even_on_connect_failure() -> None:
    route = ResolvedUpstreamRoute(
        "proxy",
        "pool",
        ResolvedProxyEndpoint("first", "http", "first.test", 8080),
        (ResolvedProxyEndpoint("second", "http", "second.test", 8080),),
    )
    session = Mock(request=AsyncMock(side_effect=aiohttp.ClientProxyConnectionError(Mock(), OSError("private"))))
    with pytest.raises(cursor.CursorClientError, match="check network/proxy egress") as exc:
        await cursor.exchange_user_api_key(api_key="crsr_test", route=route, codex_client=CodexClient(session))

    assert exc.value.code == "transport_error"
    session.request.assert_awaited_once()


async def test_owned_routed_client_closes_on_body_read_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    route = ResolvedUpstreamRoute("proxy", "pool", ResolvedProxyEndpoint("first", "http", "proxy.test", 8080))
    response = FakeResponse(200, b"")
    response.content = Mock(read=AsyncMock(side_effect=aiohttp.ClientPayloadError("private response")))
    transport_session = Mock(request=AsyncMock(return_value=response), close=AsyncMock())
    monkeypatch.setattr(cursor, "create_codex_session", lambda: transport_session)

    with pytest.raises(cursor.CursorClientError, match="check network/proxy egress") as exc:
        await cursor.fetch_current_period_usage(access_token="access", route=route)

    assert exc.value.code == "transport_error"
    assert exc.value.status_code == 200
    assert response.released
    transport_session.request.assert_awaited_once()
    transport_session.close.assert_awaited_once()


async def test_refresh_rejects_redirect_without_resending_credentials() -> None:
    response = FakeResponse(307, b"")
    session = _session(response)
    with pytest.raises(cursor.CursorClientError) as exc:
        await cursor.refresh_ide_token(refresh_token="test-token", allow_direct_egress=True, session=session)

    assert exc.value.code == "http_307"
    assert session.post.call_args.kwargs["allow_redirects"] is False
    session.post.assert_called_once()
    assert response.released


async def test_refresh_sends_json_grant_without_authorization() -> None:
    response = _json_response({"access_token": "new-access", "id_token": "new-id", "shouldLogout": False})
    session = _session(response)
    result = await cursor.refresh_ide_token(refresh_token="old-refresh", allow_direct_egress=True, session=session)

    assert result == cursor.CursorTokenRefreshResult(access_token="new-access", id_token="new-id", should_logout=False)
    assert "new-access" not in repr(result)
    assert "new-id" not in repr(result)
    assert session.post.call_args.args == ("https://api2.cursor.sh/oauth/token",)
    kwargs = session.post.call_args.kwargs
    assert kwargs["json"] == {
        "client_id": "KbZUR41cY7W6zRSdpSUJ7I7mLYBKOCmB",
        "grant_type": "refresh_token",
        "refresh_token": "old-refresh",
    }
    assert kwargs["headers"] == {"Accept": "application/json", "Content-Type": "application/json"}
    assert kwargs["skip_auto_headers"] == {"Authorization"}
    assert len(kwargs["middlewares"]) == 1
    assert response.released


@pytest.mark.parametrize("routed", [False, True])
@pytest.mark.parametrize("trust_env", [False, True])
async def test_refresh_strips_inherited_authorization_before_connect(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, routed: bool, trust_env: bool
) -> None:
    seen: list[aiohttp.ClientRequest] = []
    parser_limits = {"max_field_size": 16_384, "max_line_size": 12_288, "max_headers": 256}
    set_response_params = Mock(side_effect=aiohttp.ClientConnectionError("offline test"))
    connection = Mock(protocol=Mock(set_response_params=set_response_params))

    async def fake_connect(connector: aiohttp.TCPConnector, request: aiohttp.ClientRequest, **kwargs: object) -> Mock:
        seen.append(request)
        return connection

    monkeypatch.setattr(aiohttp.TCPConnector, "connect", fake_connect)
    headers = [("authorization", "inherited"), ("Authorization", "also-inherited")]
    netrc_path = tmp_path / "test-netrc"
    netrc_path.write_text("machine api2.cursor.sh login cursor-user password cursor-password\n")
    monkeypatch.setenv("NETRC", str(netrc_path))
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("https_proxy", "http://env-user:env-password@env-proxy.test:8080")
    async with aiohttp.ClientSession(
        headers=headers,
        trust_env=trust_env,
        max_field_size=parser_limits["max_field_size"],
        max_line_size=parser_limits["max_line_size"],
        max_headers=parser_limits["max_headers"],
    ) as session:
        original_connector = session.connector
        with pytest.raises(cursor.CursorClientError, match="check network/proxy egress"):
            if routed:
                proxy = ResolvedProxyEndpoint("first", "https", "proxy.test", 8080, "proxy-user", "proxy-password")
                route = ResolvedUpstreamRoute("proxy", "pool", proxy)
                await cursor.refresh_ide_token(refresh_token="test", route=route, codex_client=CodexClient(session))
            else:
                await cursor.refresh_ide_token(refresh_token="test", allow_direct_egress=True, session=session)
        assert session.headers.getall("Authorization") == ["inherited", "also-inherited"]
        assert session.connector is original_connector
        assert original_connector is not None and not original_connector.closed
        assert session._max_field_size == parser_limits["max_field_size"]
        assert session._max_line_size == parser_limits["max_line_size"]
        assert session._max_headers == parser_limits["max_headers"]

    set_response_params.assert_called_once()
    for name, value in parser_limits.items():
        assert set_response_params.call_args.kwargs[name] == value
    assert len(seen) == 1
    if trust_env and not routed:
        assert seen[0].proxy is not None and seen[0].proxy.host == "env-proxy.test"
    assert "Authorization" not in seen[0].headers
    if routed:
        assert seen[0].proxy_headers is not None
        assert "Authorization" not in seen[0].proxy_headers
        assert "Proxy-Authorization" in seen[0].proxy_headers


async def test_closed_session_returns_fixed_transport_error() -> None:
    async with aiohttp.ClientSession() as session:
        pass
    with pytest.raises(cursor.CursorClientError, match="^Could not reach Cursor; check network/proxy egress$") as exc:
        await cursor.refresh_ide_token(refresh_token="test", session=session, allow_direct_egress=True)
    assert exc.value.code == "transport_error"
    assert exc.value.status_code is None
    assert exc.value.__suppress_context__


@pytest.mark.parametrize("tokens", [{}, {"access_token": "", "id_token": ""}])
async def test_refresh_returns_logout_with_or_without_empty_tokens(tokens: dict[str, str]) -> None:
    session = _session(_json_response({**tokens, "shouldLogout": True}))
    result = await cursor.refresh_ide_token(refresh_token="old-refresh", allow_direct_egress=True, session=session)

    assert result.should_logout is True
    assert result.access_token == tokens.get("access_token")
    assert result.id_token == tokens.get("id_token")


async def test_usage_parses_documented_shape_and_ignores_unknown_fields() -> None:
    session = _session(
        _json_response(
            {
                "billingCycleStart": "1768399334000",
                "billingCycleEnd": 1771077734000,
                "planUsage": {
                    "totalSpend": 23222,
                    "includedSpend": 23222,
                    "bonusSpend": 0,
                    "remaining": 16778,
                    "limit": 40000,
                    "remainingBonus": False,
                    "bonusTooltip": "A tooltip",
                    "autoPercentUsed": 0,
                    "apiPercentUsed": 46.444,
                    "totalPercentUsed": 15.48,
                    "someNewField": 99,
                },
                "spendLimitUsage": {
                    "totalSpend": 0,
                    "pooledLimit": 50000,
                    "pooledUsed": 0,
                    "pooledRemaining": 50000,
                    "individualLimit": 10000,
                    "individualUsed": 0,
                    "individualRemaining": 10000,
                    "limitType": "team",
                },
                "enabled": True,
                "displayMessage": "Usage message",
                "displayThreshold": 200,
                "autoModelSelectedDisplayMessage": "Auto message",
                "namedModelSelectedDisplayMessage": "Named message",
                "unknown": True,
            }
        )
    )
    snapshot = await cursor.fetch_current_period_usage(access_token="access", allow_direct_egress=True, session=session)

    assert session.post.call_args.args == ("https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage",)
    kwargs = session.post.call_args.kwargs
    assert kwargs["json"] == {}
    assert kwargs["headers"]["Authorization"] == "Bearer access"
    assert kwargs["headers"]["Connect-Protocol-Version"] == "1"
    assert snapshot == cursor.CursorUsageSnapshot(
        billing_cycle_start_ms=1768399334000,
        billing_cycle_end_ms=1771077734000,
        plan_usage=cursor.CursorPlanUsage.model_validate(
            {
                "totalSpend": 23222,
                "includedSpend": 23222,
                "bonusSpend": 0,
                "remaining": 16778,
                "limit": 40000,
                "remainingBonus": False,
                "bonusTooltip": "A tooltip",
                "autoPercentUsed": 0.0,
                "apiPercentUsed": 46.444,
                "totalPercentUsed": 15.48,
            }
        ),
        spend_limit_usage=cursor.CursorSpendLimitUsage.model_validate(
            {
                "totalSpend": 0,
                "pooledLimit": 50000,
                "pooledUsed": 0,
                "pooledRemaining": 50000,
                "individualLimit": 10000,
                "individualUsed": 0,
                "individualRemaining": 10000,
                "limitType": "team",
            }
        ),
        enabled=True,
        display_message="Usage message",
        display_threshold=200,
        auto_model_selected_display_message="Auto message",
        named_model_selected_display_message="Named message",
    )
    assert isinstance(snapshot.plan_usage.auto_percent_used, float)
    with pytest.raises(ValidationError, match="frozen_instance"):
        setattr(snapshot.plan_usage, "limit", 1)


@pytest.mark.parametrize(
    "bad_bound",
    [True, 1.5, "tomorrow", "9" * 5000, 8_640_000_000_000_001, -8_640_000_000_000_001, "8640000000000001"],
)
async def test_usage_tolerates_invalid_optional_bounds(bad_bound: object) -> None:
    session = _session(_json_response({"planUsage": {}, "billingCycleStart": bad_bound}))
    snapshot = await cursor.fetch_current_period_usage(access_token="access", allow_direct_egress=True, session=session)
    assert snapshot.billing_cycle_start_ms is None
    assert snapshot.billing_cycle_end_ms is None
    assert snapshot.plan_usage.limit is None
    assert snapshot.spend_limit_usage is None


@pytest.mark.parametrize("bound", [-8_640_000_000_000_000, 8_640_000_000_000_000])
async def test_usage_accepts_javascript_date_limits(bound: int) -> None:
    session = _session(_json_response({"planUsage": {}, "billingCycleStart": str(bound)}))
    snapshot = await cursor.fetch_current_period_usage(access_token="access", allow_direct_egress=True, session=session)
    assert snapshot.billing_cycle_start_ms == bound


@pytest.mark.parametrize("amount", [-9_007_199_254_740_991, 9_007_199_254_740_991])
async def test_usage_accepts_safe_integer_amount_limits(amount: int) -> None:
    session = _session(_json_response({"planUsage": {"includedSpend": amount}}))
    snapshot = await cursor.fetch_current_period_usage(access_token="access", allow_direct_egress=True, session=session)
    assert snapshot.plan_usage.included_spend == amount


_Operation = Callable[..., Awaitable[object]]
_OPERATIONS: list[tuple[_Operation, str, str, int, str, str]] = [
    (cursor.exchange_user_api_key, "api_key", "code", 401, "unauthenticated", "Cursor API key exchange failed"),
    (cursor.refresh_ide_token, "refresh_token", "error", 400, "invalid_grant", "Cursor IDE token refresh failed"),
    (cursor.fetch_current_period_usage, "access_token", "code", 429, "resource_exhausted", "Cursor usage fetch failed"),
]


@pytest.mark.parametrize(("call", "credential_arg", "field", "status", "known_code", "message"), _OPERATIONS)
@pytest.mark.parametrize("body_kind", ["allowlisted", "echo", "non_json", "wrong_envelope"])
async def test_upstream_rejections_contain_no_echoed_credentials(
    call: _Operation,
    credential_arg: str,
    field: str,
    status: int,
    known_code: str,
    message: str,
    body_kind: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    credential = f"secret-{credential_arg}"
    if body_kind == "non_json":
        status = 502
        response = FakeResponse(status, f"<html>{credential}</html>".encode())
    else:
        payload = {"message": credential, "error_description": credential, "code": credential, "error": credential}
        if body_kind == "allowlisted":
            payload[field] = known_code
        if body_kind == "wrong_envelope":
            payload["error" if field == "code" else "code"] = known_code
        response = _json_response(payload, status)
    session = _session(response)
    with caplog.at_level(logging.WARNING), pytest.raises(cursor.CursorClientError) as exc:
        await call(allow_direct_egress=True, session=session, **{credential_arg: credential})

    assert exc.value.code == (known_code if body_kind == "allowlisted" else f"http_{status}")
    assert exc.value.status_code == status
    assert exc.value.message == str(exc.value) == message
    assert credential not in caplog.text
    assert credential not in "".join(traceback.format_exception(exc.value))
    assert response.released
    session.post.assert_called_once()


@pytest.mark.parametrize(("call", "credential_arg"), [(row[0], row[1]) for row in _OPERATIONS])
async def test_egress_guard_runs_before_request_with_supplied_session(call: _Operation, credential_arg: str) -> None:
    session = Mock(spec=aiohttp.ClientSession)
    with pytest.raises(ValueError, match="requires allow_direct_egress=True"):
        await call(session=session, **{credential_arg: "secret"})
    session.post.assert_not_called()


@pytest.mark.parametrize(
    ("call", "credential_arg", "body", "message"),
    [
        (cursor.exchange_user_api_key, "api_key", b"not JSON", "invalid"),
        (cursor.exchange_user_api_key, "api_key", b"[]", "invalid"),
        (cursor.exchange_user_api_key, "api_key", b"{}", "accessToken"),
        (cursor.exchange_user_api_key, "api_key", b'{"accessToken":"  "}', "accessToken"),
        (cursor.refresh_ide_token, "refresh_token", b'{"shouldLogout":false}', "access_token"),
        (cursor.refresh_ide_token, "refresh_token", b'{"shouldLogout":"true"}', "refresh response"),
        (cursor.fetch_current_period_usage, "access_token", b"{}", "planUsage"),
        (cursor.fetch_current_period_usage, "access_token", b'{"planUsage": []}', "planUsage"),
        (cursor.fetch_current_period_usage, "access_token", b'{"planUsage": {"limit":true}}', "planUsage"),
        (
            cursor.fetch_current_period_usage,
            "access_token",
            b'{"planUsage": {"includedSpend":9007199254740992}}',
            "planUsage",
        ),
        (
            cursor.fetch_current_period_usage,
            "access_token",
            b'{"planUsage": {"remaining":-9007199254740992}}',
            "planUsage",
        ),
    ],
)
async def test_invalid_success_response(call: _Operation, credential_arg: str, body: bytes, message: str) -> None:
    response = FakeResponse(200, body)
    with pytest.raises(cursor.CursorClientError, match=message) as exc:
        await call(allow_direct_egress=True, session=_session(response), **{credential_arg: "secret"})
    assert exc.value.code == "invalid_response"
    assert response.released


@pytest.mark.parametrize("literal", [b"NaN", b"Infinity", b"-Infinity"])
@pytest.mark.parametrize("status", [200, 502])
async def test_usage_rejects_non_json_constants_in_ignored_fields(literal: bytes, status: int) -> None:
    response = FakeResponse(status, b'{"planUsage": {}, "ignored": [{"value": ' + literal + b"}]}")
    with pytest.raises(cursor.CursorClientError, match="invalid JSON") as exc:
        await cursor.fetch_current_period_usage(
            access_token="access", allow_direct_egress=True, session=_session(response)
        )
    assert exc.value.code == "invalid_response"
    assert exc.value.status_code == status
    assert response.released


@pytest.mark.parametrize("extra", [b"", b" "])
async def test_usage_probes_after_exact_cap_when_eof_is_delayed(extra: bytes) -> None:
    response = FakeResponse(200, b'{"planUsage":{}}'.ljust(cursor.CURSOR_RESPONSE_MAX_BYTES) + extra)
    read = AsyncMock(side_effect=response.read)
    response.read = read
    response.at_eof = Mock(return_value=False)
    session = _session(response)
    if extra:
        with pytest.raises(cursor.CursorClientError, match="size limit") as exc:
            await cursor.fetch_current_period_usage(access_token="access", allow_direct_egress=True, session=session)
        assert exc.value.code == "invalid_response"
    else:
        snapshot = await cursor.fetch_current_period_usage(
            access_token="access", allow_direct_egress=True, session=session
        )
        assert snapshot.plan_usage.limit is None
    assert read.await_args is not None and read.await_args.args == (1,)
    assert response.bytes_read == cursor.CURSOR_RESPONSE_MAX_BYTES + len(extra)
    assert response.released


async def test_oversized_usage_stops_at_exact_cap_over_socks(monkeypatch: pytest.MonkeyPatch) -> None:
    response = FakeResponse(200, b" " * (cursor.CURSOR_RESPONSE_MAX_BYTES + 1))
    socks_session = Mock(request=AsyncMock(return_value=response), close=AsyncMock())
    monkeypatch.setattr(codex, "_socks_proxy_connector", lambda endpoint: object())
    monkeypatch.setattr(codex.aiohttp, "ClientSession", lambda **kwargs: socks_session)
    route = ResolvedUpstreamRoute("proxy", "pool", ResolvedProxyEndpoint("first", "socks5h", "proxy.test", 1080))

    with pytest.raises(cursor.CursorClientError, match="size limit") as exc:
        await cursor.fetch_current_period_usage(access_token="access", route=route, codex_client=CodexClient(Mock()))

    assert exc.value.code == "invalid_response"
    assert response.bytes_read == cursor.CURSOR_RESPONSE_MAX_BYTES + 1
    assert response.released
    socks_session.request.assert_awaited_once()
    socks_session.close.assert_awaited_once()


@pytest.mark.parametrize("status", [200, 502])
async def test_oversized_usage_stops_reading_and_releases(status: int) -> None:
    response = FakeResponse(status, b" " * (8 * cursor.CURSOR_RESPONSE_MAX_BYTES))
    with pytest.raises(cursor.CursorClientError, match="size limit") as exc:
        await cursor.fetch_current_period_usage(
            access_token="access",
            allow_direct_egress=True,
            session=_session(response),
        )

    assert exc.value.code == "invalid_response"
    assert exc.value.status_code == status
    assert response.bytes_read == cursor.CURSOR_RESPONSE_MAX_BYTES + 1
    assert response.released


async def test_refresh_transport_failure_is_safe_and_is_not_retried(caplog: pytest.LogCaptureFixture) -> None:
    session = Mock(spec=aiohttp.ClientSession)
    refresh_token = "refresh-secret"
    session.post.side_effect = aiohttp.ClientConnectionError(f"https://user:proxy-secret@proxy.test/ {refresh_token}")
    with caplog.at_level(logging.WARNING), pytest.raises(cursor.CursorClientError) as exc:
        await cursor.refresh_ide_token(refresh_token=refresh_token, allow_direct_egress=True, session=session)

    assert exc.value.code == "transport_error"
    assert exc.value.status_code is None
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__
    assert str(exc.value) == "Could not reach Cursor; check network/proxy egress"
    assert "ClientConnectionError" in caplog.text
    trace = "".join(traceback.format_exception(exc.value))
    for secret in ("proxy-secret", "refresh-secret"):
        assert secret not in caplog.text
        assert secret not in trace
    session.post.assert_called_once()
