"""Cursor Agent v1 endpoint discovery and bidirectional Run opening.

Adapted from enderzcx/cursor-agent2api revision
50b6a160fbc7bdb94330c3fc2b85292e9bd87616 (MIT); see app/third_party/cursor_agent_v1.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Final
from urllib.parse import unquote, urlsplit

import aiohttp

from app.core.clients.codex import CodexClient, create_codex_session, require_route_or_direct_egress_opt_in
from app.core.clients.cursor import CURSOR_BASE_URL, CURSOR_CONNECT_PROTOCOL_VERSION, CursorClientError, _post_json
from app.core.clients.native_egress import (
    NativeEgressClient,
    NativeEgressError,
    NativeEgressHttp2Bidi,
    NativeHttp2BidiRequest,
    discover_native_egress_client,
)
from app.core.types import JsonObject
from app.core.upstream_proxy import ResolvedProxyEndpoint, ResolvedUpstreamRoute
from app.core.utils.proxy_env import resolve_http_proxy_from_env

CURSOR_SERVER_CONFIG_PATH: Final = "/aiserver.v1.ServerConfigService/GetServerConfig"
CURSOR_AGENT_RUN_PATH: Final = "/agent.v1.AgentService/Run"
CURSOR_AGENT_CLIENT_TYPE: Final = "cli"
CURSOR_AGENT_CLIENT_VERSION: Final = "2026.08.25-3e8eec8"
_CURSOR_AGENT_OPERATION: Final = "Cursor Agent v1 run"


class CursorAgentRunError(CursorClientError):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int,
        stream: NativeEgressHttp2Bidi,
        cleanup_task: asyncio.Task[None],
    ) -> None:
        super().__init__(code, message, status_code)
        self.stream = stream
        self.cleanup_task = cleanup_task


class CursorAgentRunCancelledError(asyncio.CancelledError):
    def __init__(
        self, code: str, status_code: int, stream: NativeEgressHttp2Bidi, cleanup_task: asyncio.Task[None]
    ) -> None:
        super().__init__()
        self.code = code
        self.status_code = status_code
        self.stream = stream
        self.cleanup_task = cleanup_task


def _schedule_stream_cleanup(stream: NativeEgressHttp2Bidi) -> asyncio.Task[None]:
    return stream.cleanup_task


async def resolve_agent_base_url(
    access_token: str,
    *,
    base_url: str = CURSOR_BASE_URL,
    route: ResolvedUpstreamRoute | None,
    codex_client: CodexClient | None = None,
    session: aiohttp.ClientSession | None = None,
    allow_direct_egress: bool = False,
) -> str:
    require_route_or_direct_egress_opt_in(
        route=route, allow_direct_egress=allow_direct_egress, operation="Cursor server config fetch"
    )
    validated_base_url = validate_agent_base_url(base_url)

    async def fetch(active_session: aiohttp.ClientSession | None) -> tuple[JsonObject, int]:
        return await _post_json(
            CURSOR_SERVER_CONFIG_PATH,
            operation="Cursor server config fetch",
            credential=access_token,
            base_url=validated_base_url,
            session=active_session,
            route=route,
            codex_client=codex_client,
            allow_direct_egress=allow_direct_egress,
        )

    if route is None and session is None:
        async with create_codex_session() as direct_session:
            data, _status = await fetch(direct_session)
    else:
        data, _status = await fetch(session)
    config = data.get("agentUrlConfig")
    if not isinstance(config, dict):
        raise CursorClientError("invalid_response", "Cursor server config has no agent URL")
    primary = config.get("agentnUrl")
    fallback = config.get("agentUrl")
    candidate = primary if isinstance(primary, str) and primary.strip() else fallback
    if not isinstance(candidate, str):
        raise CursorClientError("invalid_response", "Cursor server config has no agent URL")
    return validate_agent_base_url(candidate)


def validate_agent_base_url(raw_url: str) -> str:
    try:
        parsed = urlsplit(raw_url.strip())
    except ValueError:
        raise CursorClientError("invalid_response", "Cursor server config returned an invalid Agent URL") from None
    host = (parsed.hostname or "").lower()
    try:
        parsed.port
    except ValueError:
        raise CursorClientError("invalid_response", "Cursor server config returned an invalid Agent URL") from None
    if (
        parsed.scheme.lower() != "https"
        or not host
        or (host != "cursor.sh" and not host.endswith(".cursor.sh"))
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise CursorClientError("invalid_response", "Cursor server config returned an invalid Agent URL")
    return f"https://{parsed.netloc}"


def _environment_route(route: ResolvedUpstreamRoute | None, url: str) -> ResolvedUpstreamRoute | None:
    if route is not None:
        return route
    proxy_url = resolve_http_proxy_from_env(url)
    if proxy_url is None:
        return None
    try:
        parsed = urlsplit(proxy_url)
        scheme = parsed.scheme.lower()
        if scheme not in {"http", "https", "socks5", "socks5h"} or not parsed.hostname:
            raise ValueError
        port = parsed.port or (1080 if scheme.startswith("socks") else 80 if scheme == "http" else 443)
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        endpoint = ResolvedProxyEndpoint(
            "environment",
            scheme,
            host,
            port,
            unquote(parsed.username) if parsed.username is not None else None,
            unquote(parsed.password) if parsed.password is not None else None,
        )
    except ValueError:
        raise CursorClientError("transport_error", "Cursor proxy configuration is invalid") from None
    return ResolvedUpstreamRoute("proxy", "environment", endpoint)


async def open_agent_run(
    access_token: str,
    *,
    body: bytes,
    route: ResolvedUpstreamRoute | None,
    codex_client: CodexClient | None = None,
    session: aiohttp.ClientSession | None = None,
    native_client: NativeEgressClient | None = None,
    allow_direct_egress: bool = False,
    connect_timeout_seconds: float = 30.0,
    agent_base_url: str | None = None,
    before_run: Callable[[], Awaitable[None]] | None = None,
) -> NativeEgressHttp2Bidi:
    require_route_or_direct_egress_opt_in(
        route=route, allow_direct_egress=allow_direct_egress, operation=_CURSOR_AGENT_OPERATION
    )
    discovery_base_url = validate_agent_base_url(agent_base_url or CURSOR_BASE_URL)
    effective_route = _environment_route(route, f"{discovery_base_url}{CURSOR_SERVER_CONFIG_PATH}")
    base_url = agent_base_url or await resolve_agent_base_url(
        access_token,
        route=effective_route,
        codex_client=codex_client,
        session=session if effective_route is not None else None,
        allow_direct_egress=allow_direct_egress,
    )
    base_url = validate_agent_base_url(base_url)
    active_native = native_client or discover_native_egress_client()
    if active_native is None:
        raise CursorClientError("transport_error", "Cursor Agent v1 native transport is unavailable", 503)
    proxy_url = effective_route.proxy_url if effective_route is not None else None
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/connect+proto",
        "Connect-Protocol-Version": CURSOR_CONNECT_PROTOCOL_VERSION,
        "TE": "trailers",
        "X-Cursor-Client-Type": CURSOR_AGENT_CLIENT_TYPE,
        "X-Cursor-Client-Version": CURSOR_AGENT_CLIENT_VERSION,
    }
    if before_run is not None:
        await before_run()
    try:
        stream = await active_native.http2_bidi(
            NativeHttp2BidiRequest(
                url=f"{base_url}{CURSOR_AGENT_RUN_PATH}",
                headers=headers,
                body=body,
                proxy_url=proxy_url,
                connect_timeout_seconds=connect_timeout_seconds,
            )
        )
    except NativeEgressError:
        raise CursorClientError("transport_error", "Cursor Agent v1 transport failed", 503) from None
    if stream.status != 200:
        code = {401: "unauthenticated", 403: "permission_denied", 429: "resource_exhausted"}.get(
            stream.status, f"http_{stream.status}"
        )
        try:
            await stream.aclose()
        except asyncio.CancelledError:
            raise CursorAgentRunCancelledError(code, stream.status, stream, _schedule_stream_cleanup(stream)) from None
        except NativeEgressError:
            raise CursorAgentRunError(
                code, "Cursor Agent v1 run failed", stream.status, stream, _schedule_stream_cleanup(stream)
            ) from None
        raise CursorClientError(code, "Cursor Agent v1 run failed", stream.status)
    return stream
