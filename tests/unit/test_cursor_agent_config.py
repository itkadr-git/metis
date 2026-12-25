import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app.core.clients.cursor import CursorClientError
from app.core.clients.cursor_agent_v1 import config
from app.core.clients.native_egress import NativeEgressTransportError
from app.core.upstream_proxy import ResolvedProxyEndpoint, ResolvedUpstreamRoute


async def test_resolve_agent_base_url_prefers_agentn_and_reuses_egress(monkeypatch: pytest.MonkeyPatch) -> None:
    post = AsyncMock(
        return_value=(
            {
                "agentUrlConfig": {
                    "agentnUrl": "https://agent-n.cursor.sh/",
                    "agentUrl": "https://agent.cursor.sh",
                }
            },
            200,
        )
    )
    monkeypatch.setattr(config, "_post_json", post)
    route = Mock(spec=ResolvedUpstreamRoute)
    codex_client = Mock()
    session = Mock()

    result = await config.resolve_agent_base_url(
        "secret-token",
        route=route,
        codex_client=codex_client,
        session=session,
        allow_direct_egress=False,
    )

    assert result == "https://agent-n.cursor.sh"
    assert post.await_args is not None
    kwargs = post.await_args.kwargs
    assert post.await_args.args[0] == config.CURSOR_SERVER_CONFIG_PATH
    assert kwargs["credential"] == "secret-token"
    assert kwargs["route"] is route
    assert kwargs["codex_client"] is codex_client
    assert kwargs["session"] is session
    assert kwargs["allow_direct_egress"] is False


@pytest.mark.parametrize(
    "raw_url",
    [
        "http://agent.cursor.sh",
        "https://example.com",
        "https://user:pass@agent.cursor.sh",
        "https://agent.cursor.sh/path",
        "https://agent.cursor.sh?x=1",
        "https://agent.cursor.sh#fragment",
        "https://agent.cursor.sh:bad",
    ],
)
def test_validate_agent_base_url_rejects_untrusted_or_malformed(raw_url: str) -> None:
    with pytest.raises(CursorClientError, match="invalid Agent URL"):
        config.validate_agent_base_url(raw_url)


def test_validate_agent_base_url_normalizes_root() -> None:
    assert config.validate_agent_base_url(" https://agent.cursor.sh/ ") == "https://agent.cursor.sh"


async def test_open_agent_run_uses_route_and_native_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        config,
        "resolve_agent_base_url",
        AsyncMock(return_value="https://agent.cursor.sh"),
    )
    stream = Mock(status=200)
    native = Mock()
    native.http2_bidi = AsyncMock(return_value=stream)
    route = ResolvedUpstreamRoute(
        "proxy",
        "pool",
        ResolvedProxyEndpoint("first", "socks5h", "proxy.test", 1080),
    )

    result = await config.open_agent_run(
        "secret-token",
        body=b"run-body",
        route=route,
        native_client=native,
        allow_direct_egress=False,
        connect_timeout_seconds=4.0,
    )

    assert result is stream
    assert native.http2_bidi.await_args is not None
    request = native.http2_bidi.await_args.args[0]
    assert request.url == "https://agent.cursor.sh/agent.v1.AgentService/Run"
    assert request.body == b"run-body"
    assert request.proxy_url == route.proxy_url
    assert request.connect_timeout_seconds == 4.0
    assert request.headers["Authorization"] == "Bearer secret-token"
    assert request.headers["Content-Type"] == "application/connect+proto"
    assert request.headers["Connect-Protocol-Version"] == "1"
    assert request.headers["TE"] == "trailers"
    assert request.headers["X-Cursor-Client-Type"] == "cli"


async def test_open_agent_run_direct_uses_environment_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "resolve_agent_base_url", AsyncMock(return_value="https://agent.cursor.sh"))
    monkeypatch.setattr(config, "resolve_http_proxy_from_env", lambda url: "socks5h://proxy.test:1080")
    native = Mock()
    native.http2_bidi = AsyncMock(return_value=Mock(status=200))

    await config.open_agent_run(
        "secret-token",
        body=b"run-body",
        route=None,
        native_client=native,
        allow_direct_egress=True,
    )

    assert native.http2_bidi.await_args is not None
    request = native.http2_bidi.await_args.args[0]
    assert request.proxy_url == "socks5h://proxy.test:1080"


async def test_open_agent_run_missing_native_fails_safely(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "discover_native_egress_client", lambda: None)
    with pytest.raises(CursorClientError, match="native transport is unavailable") as exc:
        await config.open_agent_run(
            "secret-token",
            body=b"run-body",
            route=None,
            allow_direct_egress=True,
            agent_base_url="https://agent.cursor.sh",
        )
    assert exc.value.status_code == 503
    assert "secret-token" not in str(exc.value)


async def test_resolve_rejects_untrusted_discovery_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    post = AsyncMock()
    monkeypatch.setattr(config, "_post_json", post)
    with pytest.raises(CursorClientError, match="invalid Agent URL"):
        await config.resolve_agent_base_url(
            "secret-token",
            base_url="http://example.com",
            route=None,
            allow_direct_egress=True,
        )
    post.assert_not_awaited()


async def test_resolve_direct_uses_same_environment_route(monkeypatch: pytest.MonkeyPatch) -> None:
    post = AsyncMock(return_value=({"agentUrlConfig": {"agentUrl": "https://agent.cursor.sh"}}, 200))
    monkeypatch.setattr(config, "_post_json", post)
    monkeypatch.setattr(config, "resolve_http_proxy_from_env", lambda url: "https://proxy.test:8443")

    route = config._environment_route(None, "https://agent.cursor.sh")
    await config.resolve_agent_base_url("secret-token", route=route, allow_direct_egress=True)

    assert post.await_args is not None
    route = post.await_args.kwargs["route"]
    assert route.endpoint.host == "proxy.test"
    assert route.endpoint.port == 8443
    assert route.endpoint.scheme == "https"


@pytest.mark.parametrize("raw_url", ["https://[bad", "https://agent.cursor.sh:bad"])
def test_validate_agent_base_url_wraps_parser_errors(raw_url: str) -> None:
    with pytest.raises(CursorClientError, match="invalid Agent URL") as exc:
        config.validate_agent_base_url(raw_url)
    assert exc.value.code == "invalid_response"


async def test_open_agent_run_closes_http_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = Mock()
    stream.status = 401
    stream.aclose = AsyncMock()
    native = Mock()
    native.http2_bidi = AsyncMock(return_value=stream)

    with pytest.raises(CursorClientError, match="run failed") as exc:
        await config.open_agent_run(
            "secret-token",
            body=b"body",
            route=None,
            native_client=native,
            allow_direct_egress=True,
            agent_base_url="https://agent.cursor.sh",
        )

    assert exc.value.code == "unauthenticated"
    assert exc.value.status_code == 401
    stream.aclose.assert_awaited_once()


async def test_open_agent_run_maps_native_failure_safely() -> None:
    native = Mock()
    native.http2_bidi = AsyncMock(side_effect=NativeEgressTransportError("secret-token in transport error"))
    with pytest.raises(CursorClientError, match="transport failed") as exc:
        await config.open_agent_run(
            "secret-token",
            body=b"body",
            route=None,
            native_client=native,
            allow_direct_egress=True,
            agent_base_url="https://agent.cursor.sh",
        )
    assert exc.value.status_code == 503
    assert "secret-token" not in str(exc.value)


async def test_resolve_requires_direct_opt_in_before_environment_route() -> None:
    with pytest.raises(ValueError, match="allow_direct_egress=True"):
        await config.resolve_agent_base_url("secret-token", route=None, allow_direct_egress=False)


def test_environment_route_preserves_percent_encoded_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        config,
        "resolve_http_proxy_from_env",
        lambda url: "https://user%40:p%40ss@proxy.test:8443",
    )
    route = config._environment_route(None, "https://agent.cursor.sh")
    assert route is not None
    assert route.proxy_url == "https://user%40:p%40ss@proxy.test:8443"


async def test_open_agent_run_preserves_stream_when_cleanup_fails() -> None:
    stream = Mock()
    stream.status = 401
    stream.aclose = AsyncMock(side_effect=NativeEgressTransportError("cancel failed"))
    native = Mock()
    native.http2_bidi = AsyncMock(return_value=stream)

    with pytest.raises(config.CursorAgentRunError, match="run failed") as exc:
        await config.open_agent_run(
            "secret-token",
            body=b"body",
            route=None,
            native_client=native,
            allow_direct_egress=True,
            agent_base_url="https://agent.cursor.sh",
        )

    assert exc.value.stream is stream
    assert exc.value.cleanup_task is stream.cleanup_task
    stream.aclose.assert_awaited_once()


async def test_open_validates_agent_override_before_proxy_resolution() -> None:
    with pytest.raises(CursorClientError, match="invalid Agent URL") as exc:
        await config.open_agent_run(
            "secret-token",
            body=b"body",
            route=None,
            allow_direct_egress=True,
            agent_base_url="https://[bad",
        )
    assert exc.value.code == "invalid_response"


def test_environment_route_preserves_ipv6_brackets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "resolve_http_proxy_from_env", lambda url: "https://[2001:db8::1]:8443")
    route = config._environment_route(None, "https://agent.cursor.sh")
    assert route is not None
    assert route.proxy_url == "https://[2001:db8::1]:8443"


async def test_open_agent_run_preserves_stream_after_cancellation() -> None:
    stream = Mock()
    stream.status = 401
    stream.aclose = AsyncMock(side_effect=asyncio.CancelledError)
    native = Mock()
    native.http2_bidi = AsyncMock(return_value=stream)

    with pytest.raises(config.CursorAgentRunCancelledError) as exc:
        await config.open_agent_run(
            "secret-token",
            body=b"body",
            route=None,
            native_client=native,
            allow_direct_egress=True,
            agent_base_url="https://agent.cursor.sh",
        )

    assert exc.value.stream is stream
    assert exc.value.cleanup_task is stream.cleanup_task
    stream.aclose.assert_awaited_once()


async def test_open_direct_discovery_does_not_reuse_proxy_session(monkeypatch: pytest.MonkeyPatch) -> None:
    resolve = AsyncMock(return_value="https://agent.cursor.sh")
    monkeypatch.setattr(config, "resolve_agent_base_url", resolve)
    monkeypatch.setattr(config, "resolve_http_proxy_from_env", lambda url: None)
    native = Mock()
    native.http2_bidi = AsyncMock(return_value=Mock(status=200))
    proxy_session = Mock()

    await config.open_agent_run(
        "secret-token",
        body=b"body",
        route=None,
        session=proxy_session,
        native_client=native,
        allow_direct_egress=True,
    )

    assert resolve.await_args is not None
    assert resolve.await_args.kwargs["session"] is None
