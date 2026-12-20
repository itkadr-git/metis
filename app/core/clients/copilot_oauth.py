"""GitHub Copilot auth client: device flow on ``github.com`` plus the Copilot
session-token exchange.

First isolated GitHub Copilot-layer building block, mirroring the xAI
device-flow client. Public integration facts only, no persistence and no
routing:

- the OAuth device authorization endpoint (``github.com/login/device/code``),
- the token endpoint (``github.com/login/oauth/access_token``),
- the public VS Code Copilot Chat OAuth client id
  (``Iv1.b507a08c87ecfe98``) and the ``read:user`` scope,
- the Copilot session-token exchange (``api.github.com
  /copilot_internal/v2/token``) with the editor headers the public VS Code
  Copilot Chat client sends.

The flow is two-stage by upstream design: the device flow mints a durable
GitHub user token (``ghu_...``), and that durable token is exchanged for the
short-lived Copilot session token that carries ``expires_at``, ``refresh_in``
and the Copilot API endpoint. Exchanges reuse the shared aiohttp session
(proxy-aware) or a resolved upstream route, and direct egress stays behind
the same ``allow_direct_egress`` opt-in as every other client here.

Every error is a fixed, credential-safe string: server ``error_description``
and GitHub API ``message`` text, transport exception text and URLs can embed
tokens or proxy credentials, so none of them ever reach an exception message
or a log line. Response bodies are bounded by ``COPILOT_MAX_RESPONSE_BYTES``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Final
from urllib.parse import quote, urlencode

import aiohttp
from aiohttp_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError
from pydantic import BaseModel, ConfigDict, StrictStr, ValidationError

from app.core.clients.codex import (
    CodexClient,
    CodexTransportError,
    create_codex_session,
    require_route_or_direct_egress_opt_in,
)
from app.core.clients.http import lease_http_session
from app.core.types import JsonObject
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.request_id import get_request_id
from app.core.utils.time import from_epoch_seconds, to_utc_naive

logger = logging.getLogger(__name__)

# Public GitHub OAuth facts (RFC 8628 device flow on github.com).
GITHUB_AUTH_BASE_URL: Final[str] = "https://github.com"
GITHUB_DEVICE_CODE_PATH: Final[str] = "/login/device/code"
GITHUB_ACCESS_TOKEN_PATH: Final[str] = "/login/oauth/access_token"
# The public (published, non-secret) VS Code Copilot Chat OAuth client id.
COPILOT_OAUTH_CLIENT_ID: Final[str] = "Iv1.b507a08c87ecfe98"
COPILOT_OAUTH_SCOPE: Final[str] = "read:user"
GITHUB_DEVICE_GRANT_TYPE: Final[str] = "urn:ietf:params:oauth:grant-type:device_code"

# Public API host serving the Copilot session-token exchange.
GITHUB_API_BASE_URL: Final[str] = "https://api.github.com"
COPILOT_TOKEN_EXCHANGE_PATH: Final[str] = "/copilot_internal/v2/token"

# Editor identity headers the public VS Code Copilot Chat client sends to the
# session exchange; the exchange rejects clients without them.
COPILOT_EXCHANGE_EDITOR_HEADERS: Final[dict[str, str]] = {
    "User-Agent": "GitHubCopilotChat/0.26.7",
    "Editor-Version": "vscode/1.99.3",
    "Editor-Plugin-Version": "copilot-chat/0.26.7",
    "Copilot-Integration-Id": "vscode-chat",
}

# Total timeout of one Copilot auth HTTP exchange (device code, token poll,
# session exchange); fixed like ``OAUTH_TIMEOUT_SECONDS``. Callers may still
# pass an explicit ``timeout_seconds``.
COPILOT_OAUTH_TIMEOUT_SECONDS: Final[float] = 30.0
# Auth payloads are small JSON documents; anything larger is rejected instead
# of read unbounded.
COPILOT_MAX_RESPONSE_BYTES: Final[int] = 1_048_576

# RFC 8628 §3.2 defaults when the device response omits ``interval`` or
# ``expires_in`` (GitHub normally reports ~900 seconds).
COPILOT_DEVICE_DEFAULT_INTERVAL_SECONDS: Final[int] = 5
COPILOT_DEVICE_DEFAULT_EXPIRES_IN_SECONDS: Final[int] = 600
# RFC 8628 §3.5: each ``slow_down`` response extends the poll interval by 5s.
COPILOT_SLOW_DOWN_BACKOFF_SECONDS: Final[int] = 5

# Fixed credential-safe transport failure: aiohttp / proxy / native-egress
# exception text can embed the target URL and proxy credentials, so only the
# exception class name is logged and the message below is the only surface.
COPILOT_TRANSPORT_ERROR_CODE: Final[str] = "transport_error"
COPILOT_TRANSPORT_ERROR_MESSAGE: Final[str] = "Could not reach the GitHub auth server; check network/proxy egress"

# Fixed credential-safe messages for known OAuth error codes. Server-provided
# ``error_description`` text and GitHub API ``message`` text are never echoed:
# both are server-controlled free text that could carry token fragments, so
# the code is matched against this allowlist and every message below is a
# repository constant.
COPILOT_OAUTH_ERROR_MESSAGES: Final[dict[str, str]] = {
    "authorization_pending": "GitHub authorization is still pending",
    "slow_down": "GitHub authorization polling is too fast",
    "access_denied": "GitHub authorization was denied",
    "expired_token": "GitHub device code expired",
    "bad_credentials": "GitHub token was rejected",
    "duplicate_device_code": "GitHub device flow request was duplicated",
    "incorrect_client_credentials": "GitHub OAuth client id was rejected",
    "incorrect_device_code": "GitHub device code was rejected",
    "device_flow_disabled": "GitHub device flow is disabled for this client id",
    "invalid_grant": "GitHub token was rejected",
    "invalid_request": "Copilot auth request was rejected",
    "unsupported_grant_type": "GitHub auth request used an unsupported grant type",
}
COPILOT_UNKNOWN_ERROR_MESSAGE: Final[str] = "GitHub auth request failed"

INVALID_RESPONSE_CODE: Final[str] = "invalid_response"
COPILOT_RESPONSE_TOO_LARGE_MESSAGE: Final[str] = "GitHub response exceeded the response size limit"


class CopilotOAuthError(Exception):
    """One Copilot auth failure with a fixed credential-safe message."""

    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class CopilotDeviceCode:
    device_code: str
    user_code: str
    verification_url: str
    verification_url_complete: str | None
    interval_seconds: int
    expires_in_seconds: int


@dataclass(frozen=True, slots=True)
class GitHubTokens:
    """The durable GitHub token minted by the device flow.

    GitHub's device flow returns a long-lived ``ghu_`` token today, with no
    refresh token and no server-side lifetime, so ``refresh_token`` and
    ``expires_at`` stay ``None``: they are reserved so a future GitHub refresh
    behavior can populate them without reshaping the model. ``expires_at`` is
    computed only when the server actually reports ``expires_in``.
    """

    github_token: str
    token_type: str | None = None
    scope: str | None = None
    refresh_token: str | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CopilotDevicePending:
    """Authorization is still pending; keep polling.

    ``slow_down`` reports an RFC 8628 ``slow_down`` response: the caller must
    widen the next interval (see ``next_poll_interval``) before polling again.
    """

    slow_down: bool = False


@dataclass(frozen=True, slots=True)
class CopilotSessionToken:
    """The short-lived Copilot session token behind a durable GitHub token.

    ``expires_at`` is the server's epoch second converted to naive UTC;
    ``refresh_in_seconds`` carries the newer refresh hint when the exchange
    reports one; ``api_endpoint`` is the Copilot API base (``endpoints.api``)
    the session is valid against.
    """

    token: str
    expires_at: datetime
    refresh_in_seconds: int | None
    api_endpoint: str


class _DeviceAuthorizationPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    device_code: StrictStr | None = None
    user_code: StrictStr | None = None
    verification_uri: StrictStr | None = None
    verification_uri_complete: StrictStr | None = None
    expires_in: int | None = None
    interval: int | None = None
    error: StrictStr | None = None
    error_description: StrictStr | None = None


class _AccessTokenPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    access_token: StrictStr | None = None
    refresh_token: StrictStr | None = None
    token_type: StrictStr | None = None
    scope: StrictStr | None = None
    expires_in: int | None = None
    error: StrictStr | None = None
    error_description: StrictStr | None = None


class _CopilotEndpointsPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    api: StrictStr | None = None


class _CopilotTokenPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    token: StrictStr | None = None
    expires_at: int | None = None
    refresh_in: int | None = None
    endpoints: _CopilotEndpointsPayload | None = None


@dataclass(frozen=True, slots=True)
class _Outcome:
    status: int
    payload: JsonObject | None
    truncated: bool


def next_poll_interval(base_interval_seconds: int, slow_down_count: int = 0) -> int:
    """Return the next poll interval widened by the RFC 8628 ``slow_down`` backoff."""
    widened = max(slow_down_count, 0) * COPILOT_SLOW_DOWN_BACKOFF_SECONDS
    return base_interval_seconds + widened


async def request_github_device_code(
    *,
    base_url: str | None = None,
    client_id: str | None = None,
    scope: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> CopilotDeviceCode:
    """Start a GitHub device authorization (RFC 8628 §3.1)."""
    auth_base = (base_url or GITHUB_AUTH_BASE_URL).rstrip("/")
    url = f"{auth_base}{GITHUB_DEVICE_CODE_PATH}"
    outcome = await _exchange(
        "POST",
        url,
        payload={
            "client_id": client_id or COPILOT_OAUTH_CLIENT_ID,
            "scope": scope or COPILOT_OAUTH_SCOPE,
        },
        headers=_form_headers(),
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
        operation="Copilot device authorization",
    )
    if outcome.truncated:
        raise _response_too_large(outcome.status)
    data = outcome.payload or {}
    code = _extract_error_code(data)
    if outcome.status >= 400 or code is not None:
        raise _copilot_error_from_code(code or "", status_code=outcome.status)
    try:
        payload = _DeviceAuthorizationPayload.model_validate(data)
    except ValidationError:
        logger.warning("Copilot device code response invalid request_id=%s", get_request_id())
        raise CopilotOAuthError(INVALID_RESPONSE_CODE, "Copilot auth response invalid") from None
    device_code = payload.device_code
    user_code = payload.user_code
    verification_url = payload.verification_uri or payload.verification_uri_complete
    if not device_code or not user_code or not verification_url:
        logger.warning("Copilot device code response missing fields request_id=%s", get_request_id())
        raise CopilotOAuthError(INVALID_RESPONSE_CODE, "Copilot auth response missing fields")
    interval = (
        payload.interval if payload.interval and payload.interval > 0 else COPILOT_DEVICE_DEFAULT_INTERVAL_SECONDS
    )
    expires_in = (
        payload.expires_in
        if payload.expires_in and payload.expires_in > 0
        else COPILOT_DEVICE_DEFAULT_EXPIRES_IN_SECONDS
    )
    return CopilotDeviceCode(
        device_code=device_code,
        user_code=user_code,
        verification_url=verification_url,
        verification_url_complete=payload.verification_uri_complete,
        interval_seconds=interval,
        expires_in_seconds=expires_in,
    )


async def poll_github_device_token(
    *,
    device_code: str,
    base_url: str | None = None,
    client_id: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
    now: datetime | None = None,
) -> GitHubTokens | CopilotDevicePending:
    """Poll the GitHub token endpoint once (RFC 8628 §3.4/§3.5).

    ``CopilotDevicePending`` covers ``authorization_pending``/``slow_down``;
    ``access_denied`` and ``expired_token`` raise :class:`CopilotOAuthError` so
    the caller can stop the poll loop. GitHub reports these error codes in the
    response body even alongside HTTP 200, so the code is read from the
    payload regardless of the status.
    """
    auth_base = (base_url or GITHUB_AUTH_BASE_URL).rstrip("/")
    url = f"{auth_base}{GITHUB_ACCESS_TOKEN_PATH}"
    outcome = await _exchange(
        "POST",
        url,
        payload={
            "grant_type": GITHUB_DEVICE_GRANT_TYPE,
            "device_code": device_code,
            "client_id": client_id or COPILOT_OAUTH_CLIENT_ID,
        },
        headers=_form_headers(),
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
        operation="Copilot device token poll",
    )
    if outcome.truncated:
        raise _response_too_large(outcome.status)
    try:
        payload = _AccessTokenPayload.model_validate(outcome.payload or {})
    except ValidationError:
        logger.warning("Copilot token response invalid request_id=%s", get_request_id())
        raise CopilotOAuthError(INVALID_RESPONSE_CODE, "Copilot auth response invalid") from None
    code = payload.error
    if code in ("authorization_pending", "slow_down"):
        return CopilotDevicePending(slow_down=code == "slow_down")
    if code is not None:
        raise _copilot_error_from_code(code, status_code=outcome.status)
    if payload.access_token is None:
        if outcome.status >= 400:
            raise _copilot_error_from_code("", status_code=outcome.status)
        logger.warning("Copilot token response missing tokens request_id=%s", get_request_id())
        raise CopilotOAuthError(INVALID_RESPONSE_CODE, "Copilot auth response missing tokens")
    return _parse_github_tokens(payload, now=now)


async def exchange_copilot_session_token(
    *,
    github_token: str,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
    now: datetime | None = None,
) -> CopilotSessionToken:
    """Exchange the durable GitHub token for a short-lived Copilot session.

    ``now`` MAY be injected for deterministic ``expires_at`` handling; the
    conversion itself always follows the server's epoch second.
    """
    if not github_token:
        raise CopilotOAuthError("invalid_request", "Copilot session exchange requires a GitHub token")
    api_base = (base_url or GITHUB_API_BASE_URL).rstrip("/")
    url = f"{api_base}{COPILOT_TOKEN_EXCHANGE_PATH}"
    outcome = await _exchange(
        "GET",
        url,
        payload=None,
        headers=_session_exchange_headers(github_token),
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
        operation="Copilot session exchange",
    )
    if outcome.truncated:
        raise _response_too_large(outcome.status)
    if outcome.status >= 400:
        data = outcome.payload or {}
        code = _extract_error_code(data)
        raise _copilot_error_from_code(code or "", status_code=outcome.status)
    try:
        payload = _CopilotTokenPayload.model_validate(outcome.payload or {})
    except ValidationError:
        logger.warning("Copilot session response invalid request_id=%s", get_request_id())
        raise CopilotOAuthError(INVALID_RESPONSE_CODE, "Copilot session response invalid") from None
    api_endpoint = payload.endpoints.api if payload.endpoints is not None else None
    if not payload.token or not api_endpoint:
        logger.warning("Copilot session response missing fields request_id=%s", get_request_id())
        raise CopilotOAuthError(INVALID_RESPONSE_CODE, "Copilot session response missing fields")
    if payload.expires_at is None or payload.expires_at <= 0:
        logger.warning("Copilot session response missing expiry request_id=%s", get_request_id())
        raise CopilotOAuthError(INVALID_RESPONSE_CODE, "Copilot session response missing expiry")
    try:
        parsed = from_epoch_seconds(payload.expires_at)
    except (OverflowError, OSError, ValueError):
        logger.warning("Copilot session response invalid expiry request_id=%s", get_request_id())
        raise CopilotOAuthError(INVALID_RESPONSE_CODE, "Copilot session response invalid expiry") from None
    expires_at = to_utc_naive(parsed) if parsed is not None else None
    if expires_at is None:
        raise CopilotOAuthError(INVALID_RESPONSE_CODE, "Copilot session response invalid expiry")
    refresh_in = payload.refresh_in if payload.refresh_in and payload.refresh_in > 0 else None
    return CopilotSessionToken(
        token=payload.token,
        expires_at=expires_at,
        refresh_in_seconds=refresh_in,
        api_endpoint=api_endpoint,
    )


def _parse_github_tokens(payload: _AccessTokenPayload, *, now: datetime | None) -> GitHubTokens:
    expires_in = payload.expires_in
    expires_at = None
    if expires_in is not None and expires_in > 0:
        moment = now if now is not None else datetime.now(timezone.utc)
        expires_at = to_utc_naive(moment) + timedelta(seconds=expires_in)
    return GitHubTokens(
        github_token=payload.access_token or "",
        token_type=payload.token_type,
        scope=payload.scope,
        refresh_token=payload.refresh_token,
        expires_at=expires_at,
    )


def _extract_error_code(data: JsonObject) -> str | None:
    raw_error = data.get("error")
    if isinstance(raw_error, str) and raw_error:
        return raw_error
    if isinstance(raw_error, dict):
        nested = raw_error.get("code") or raw_error.get("error")
        if isinstance(nested, str) and nested:
            return nested
    return None


def _copilot_error_from_code(code: str, *, status_code: int | None) -> CopilotOAuthError:
    resolved_code = code if code in COPILOT_OAUTH_ERROR_MESSAGES else _status_error_code(status_code)
    message = COPILOT_OAUTH_ERROR_MESSAGES.get(resolved_code, COPILOT_UNKNOWN_ERROR_MESSAGE)
    return CopilotOAuthError(resolved_code, message, status_code)


def _status_error_code(status_code: int | None) -> str:
    return f"http_{status_code}" if status_code else "invalid_response"


def _response_too_large(status: int) -> CopilotOAuthError:
    return CopilotOAuthError(INVALID_RESPONSE_CODE, COPILOT_RESPONSE_TOO_LARGE_MESSAGE, status or None)


def _form_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    request_id = get_request_id()
    if request_id:
        headers["x-request-id"] = request_id
    return headers


def _session_exchange_headers(github_token: str) -> dict[str, str]:
    headers: dict[str, str] = {
        "Accept": "application/json",
        "Authorization": f"Bearer {github_token}",
        **COPILOT_EXCHANGE_EDITOR_HEADERS,
    }
    request_id = get_request_id()
    if request_id:
        headers["x-request-id"] = request_id
    return headers


async def _exchange(
    method: str,
    url: str,
    *,
    payload: dict[str, str] | None,
    headers: dict[str, str],
    timeout_seconds: float | None,
    session: aiohttp.ClientSession | None,
    route: ResolvedUpstreamRoute | None,
    codex_client: CodexClient | None,
    allow_direct_egress: bool,
    operation: str,
) -> _Outcome:
    """Perform one Copilot auth HTTP exchange over the route or direct egress."""
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation=operation,
    )
    if route is not None:
        resp = await _request_via_route(
            method,
            url,
            route=route,
            codex_client=codex_client,
            operation=operation,
            payload=payload,
            headers=headers,
            timeout_seconds=timeout_seconds,
        )
        return await _read_outcome(resp)
    async with lease_http_session(session) as client_session:
        async with _guarded_request(
            client_session,
            method,
            url,
            payload=payload,
            headers=headers,
            timeout_seconds=timeout_seconds,
        ) as resp:
            return await _read_outcome(resp)


async def _request_via_route(
    method: str,
    url: str,
    *,
    route: ResolvedUpstreamRoute,
    codex_client: CodexClient | None,
    operation: str,
    payload: dict[str, str] | None,
    headers: dict[str, str],
    timeout_seconds: float | None,
) -> Any:
    owns_codex_client = codex_client is None
    active_codex_client = codex_client or CodexClient(create_codex_session())
    try:
        kwargs: dict[str, Any] = {
            "headers": headers,
            "timeout": timeout_seconds or COPILOT_OAUTH_TIMEOUT_SECONDS,
        }
        if payload is not None:
            kwargs["data"] = urlencode(payload, quote_via=quote)
        return await active_codex_client.request(method, url, route=route, **kwargs)
    except CodexTransportError as exc:
        logger.warning(
            "Copilot auth transport failure request_id=%s exception_type=%s",
            get_request_id(),
            type(exc).__name__,
        )
        raise CopilotOAuthError(COPILOT_TRANSPORT_ERROR_CODE, COPILOT_TRANSPORT_ERROR_MESSAGE) from None
    finally:
        if owns_codex_client:
            await active_codex_client.close()


@asynccontextmanager
async def _guarded_request(
    client_session: aiohttp.ClientSession,
    method: str,
    url: str,
    *,
    payload: dict[str, str] | None,
    headers: dict[str, str],
    timeout_seconds: float | None,
) -> AsyncGenerator[aiohttp.ClientResponse]:
    """Send one request, translating transport failures into ``CopilotOAuthError``.

    Mirrors the xAI/OAuth-client boundary: connection, proxy, TLS, read and
    timeout failures all map to the fixed credential-safe transport error.
    Only the exception class name is logged because transport messages embed
    the target URL and proxy credentials; the raise is unchained so no
    traceback up the stack prints them either.
    """

    timeout = aiohttp.ClientTimeout(total=timeout_seconds or COPILOT_OAUTH_TIMEOUT_SECONDS)
    try:
        if method == "GET":
            async with client_session.get(url, headers=headers, timeout=timeout) as resp:
                yield resp
        else:
            data = urlencode(payload, quote_via=quote) if payload is not None else None
            async with client_session.post(url, headers=headers, data=data, timeout=timeout) as resp:
                yield resp
    except (
        aiohttp.ClientError,
        asyncio.TimeoutError,
        ProxyConnectionError,
        ProxyError,
        ProxyTimeoutError,
    ) as exc:
        logger.warning(
            "Copilot auth transport failure request_id=%s exception_type=%s",
            get_request_id(),
            type(exc).__name__,
        )
        raise CopilotOAuthError(COPILOT_TRANSPORT_ERROR_CODE, COPILOT_TRANSPORT_ERROR_MESSAGE) from None


async def _read_outcome(resp: Any) -> _Outcome:
    """Read one response body bounded by ``COPILOT_MAX_RESPONSE_BYTES``."""
    text, truncated = await _read_body(resp, max_bytes=COPILOT_MAX_RESPONSE_BYTES)
    payload = None if truncated else _parse_json_body(text)
    return _Outcome(status=_response_status(resp), payload=payload, truncated=truncated)


async def _read_body(resp: Any, *, max_bytes: int) -> tuple[str, bool]:
    """Read a response body capped at ``max_bytes`` bytes.

    Handles the aiohttp streaming response (bounded ``content.read``), the
    buffered route-transport response (``content`` bytes), generic duck types
    with ``read()``/``text()``, and buffered ``json()`` responses. Returns the
    decoded text and whether the cap cut the body short.
    """
    content = getattr(resp, "content", None)
    raw: bytes | None = None
    if isinstance(content, aiohttp.StreamReader):
        raw = bytes(await content.read(max_bytes + 1))
    elif isinstance(content, (bytes, bytearray)):
        raw = bytes(content)
    else:
        read = getattr(resp, "read", None)
        if callable(read):
            raw = bytes(await read())
    if raw is None:
        text = getattr(resp, "text", None)
        if callable(text):
            text_value = text()
            if hasattr(text_value, "__await__"):
                text_value = await text_value
            if isinstance(text_value, str):
                return text_value, False
        data = await _read_json_response(resp)
        return json.dumps(data), False
    truncated = len(raw) > max_bytes
    return raw[:max_bytes].decode("utf-8", errors="replace"), truncated


async def _read_json_response(resp: Any) -> JsonObject:
    json_method = getattr(resp, "json", None)
    try:
        if callable(json_method):
            data = json_method()
            if hasattr(data, "__await__"):
                data = await data
        else:
            return {}
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _response_status(resp: Any) -> int:
    return int(getattr(resp, "status_code", getattr(resp, "status", 0)))


def _parse_json_body(text: str) -> JsonObject | None:
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None
