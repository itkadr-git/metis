"""xAI (Grok) device OAuth client: RFC 8628 device flow against ``auth.x.ai``.

First isolated Grok-layer building block. Public facts only, no persistence and
no routing: the device authorization endpoint (``/oauth2/device/code``), the
token endpoint (``/oauth2/token``), the public Grok CLI client id and the Grok
CLI scope set. Exchanges reuse the shared aiohttp session (proxy-aware) or a
resolved upstream route, and direct egress stays behind the same
``allow_direct_egress`` opt-in as every other client here.

Every error is a fixed, credential-safe string: server ``error_description``
text, transport exception text and URLs can embed tokens or proxy credentials,
so none of them ever reach an exception message or a log line.
"""

from __future__ import annotations

import asyncio
import base64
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
from app.core.clients.http import _safe_json, lease_http_session
from app.core.types import JsonObject
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.request_id import get_request_id
from app.core.utils.time import from_epoch_seconds, to_utc_naive

logger = logging.getLogger(__name__)

# Public xAI OAuth facts (RFC 8628 device flow on the shared xAI auth host).
XAI_AUTH_BASE_URL: Final[str] = "https://auth.x.ai"
XAI_DEVICE_CODE_PATH: Final[str] = "/oauth2/device/code"
XAI_TOKEN_PATH: Final[str] = "/oauth2/token"
XAI_OAUTH_CLIENT_ID: Final[str] = "b1a00492-073a-47ea-816f-4c329264a828"
XAI_OAUTH_SCOPE: Final[str] = "openid profile email offline_access grok-cli:access api:access"
XAI_DEVICE_GRANT_TYPE: Final[str] = "urn:ietf:params:oauth:grant-type:device_code"

# Total timeout of one xAI OAuth HTTP exchange (device code, token poll,
# refresh); fixed like ``OAUTH_TIMEOUT_SECONDS``. Callers may still pass an
# explicit ``timeout_seconds``.
XAI_OAUTH_TIMEOUT_SECONDS: Final[float] = 30.0

# RFC 8628 §3.2 defaults when the server omits ``interval``/``expires_in``.
XAI_DEVICE_DEFAULT_INTERVAL_SECONDS: Final[int] = 5
XAI_DEVICE_DEFAULT_EXPIRES_IN_SECONDS: Final[int] = 600
# RFC 8628 §3.5: each ``slow_down`` response extends the poll interval by 5s.
XAI_SLOW_DOWN_BACKOFF_SECONDS: Final[int] = 5

# Fixed credential-safe transport failure: aiohttp / proxy / native-egress
# exception text can embed the target URL and proxy credentials, so only the
# exception class name is logged and the message below is the only surface.
XAI_TRANSPORT_ERROR_CODE: Final[str] = "transport_error"
XAI_TRANSPORT_ERROR_MESSAGE: Final[str] = "Could not reach the xAI auth server; check network/proxy egress"

# Fixed credential-safe messages for known OAuth error codes. Server-provided
# ``error_description`` text is never echoed: it is server-controlled free text
# that could carry token fragments, so the code is matched against this
# allowlist and every message below is a repository constant.
XAI_OAUTH_ERROR_MESSAGES: Final[dict[str, str]] = {
    "authorization_pending": "xAI authorization is still pending",
    "slow_down": "xAI authorization polling is too fast",
    "access_denied": "xAI authorization was denied",
    "expired_token": "xAI device code expired",
    "invalid_grant": "xAI refresh token was rejected",
    "invalid_client": "xAI OAuth client id was rejected",
    "invalid_request": "xAI auth request was rejected",
    "invalid_token": "xAI access token was rejected",
    "unauthorized_client": "xAI client is not authorized for this grant",
    "unsupported_grant_type": "xAI auth request used an unsupported grant type",
}
XAI_UNKNOWN_ERROR_MESSAGE: Final[str] = "xAI auth request failed"


class XaiOAuthError(Exception):
    """One xAI OAuth failure with a fixed credential-safe message."""

    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class XaiDeviceCode:
    device_code: str
    user_code: str
    verification_url: str
    verification_url_complete: str | None
    interval_seconds: int
    expires_in_seconds: int


@dataclass(frozen=True, slots=True)
class XaiTokens:
    access_token: str
    refresh_token: str | None
    # Naive UTC (repo convention); ``None`` only when the server omits ``expires_in``.
    expires_at: datetime | None
    scope: str | None
    # OIDC id token from the same response, when the server issues one; carried
    # verbatim so persistence can store it with the other credentials.
    id_token: str | None = None


@dataclass(frozen=True, slots=True)
class XaiDevicePending:
    """Authorization is still pending; keep polling.

    ``slow_down`` reports an RFC 8628 ``slow_down`` response: the caller must
    widen the next interval (see ``next_poll_interval``) before polling again.
    """

    slow_down: bool = False


@dataclass(frozen=True, slots=True)
class XaiAccountClaims:
    subject: str | None
    email: str | None
    name: str | None
    expires_at: datetime | None


class _XaiDeviceAuthorizationPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    device_code: StrictStr | None = None
    user_code: StrictStr | None = None
    verification_uri: StrictStr | None = None
    verification_uri_complete: StrictStr | None = None
    expires_in: int | None = None
    interval: int | None = None
    error: StrictStr | None = None
    error_description: StrictStr | None = None


class _XaiTokenPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    access_token: StrictStr | None = None
    refresh_token: StrictStr | None = None
    id_token: StrictStr | None = None
    token_type: StrictStr | None = None
    scope: StrictStr | None = None
    expires_in: int | None = None
    error: StrictStr | None = None
    error_description: StrictStr | None = None


def next_poll_interval(base_interval_seconds: int, slow_down_count: int = 0) -> int:
    """Return the next poll interval widened by the RFC 8628 ``slow_down`` backoff."""
    widened = max(slow_down_count, 0) * XAI_SLOW_DOWN_BACKOFF_SECONDS
    return base_interval_seconds + widened


def extract_xai_account_claims(token: str) -> XaiAccountClaims:
    """Extract account claims from an xAI JWT (unverified payload decode).

    Identity-only helper: returns claim strings and expiry, never the token
    itself. Malformed tokens yield empty claims. Nothing is logged here.
    """
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return XaiAccountClaims(subject=None, email=None, name=None, expires_at=None)
        payload = parts[1]
        padding = "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload + padding))
        if not isinstance(data, dict):
            return XaiAccountClaims(subject=None, email=None, name=None, expires_at=None)
    except Exception:
        return XaiAccountClaims(subject=None, email=None, name=None, expires_at=None)
    raw_subject = data.get("sub")
    raw_email = data.get("email")
    raw_name = data.get("name")
    return XaiAccountClaims(
        subject=raw_subject if isinstance(raw_subject, str) else None,
        email=raw_email if isinstance(raw_email, str) else None,
        name=raw_name if isinstance(raw_name, str) else None,
        expires_at=_claim_expiry(data.get("exp")),
    )


async def request_xai_device_code(
    *,
    base_url: str | None = None,
    client_id: str | None = None,
    scope: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> XaiDeviceCode:
    """Start an xAI device authorization (RFC 8628 §3.1)."""
    auth_base = (base_url or XAI_AUTH_BASE_URL).rstrip("/")
    url = f"{auth_base}{XAI_DEVICE_CODE_PATH}"
    status, data = await _post_xai_form(
        url,
        payload={
            "client_id": client_id or XAI_OAUTH_CLIENT_ID,
            "scope": scope or XAI_OAUTH_SCOPE,
        },
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
    )
    code = _extract_error_code(data)
    if status >= 400 or code is not None:
        raise _xai_error_from_code(code or "", status_code=status)
    try:
        payload = _XaiDeviceAuthorizationPayload.model_validate(data)
    except ValidationError:
        logger.warning("xAI device code response invalid request_id=%s", get_request_id())
        raise XaiOAuthError("invalid_response", "xAI auth response invalid") from None
    device_code = payload.device_code
    user_code = payload.user_code
    verification_url = payload.verification_uri or payload.verification_uri_complete
    if not device_code or not user_code or not verification_url:
        logger.warning("xAI device code response missing fields request_id=%s", get_request_id())
        raise XaiOAuthError("invalid_response", "xAI auth response missing fields")
    interval = payload.interval if payload.interval and payload.interval > 0 else XAI_DEVICE_DEFAULT_INTERVAL_SECONDS
    expires_in = (
        payload.expires_in if payload.expires_in and payload.expires_in > 0 else XAI_DEVICE_DEFAULT_EXPIRES_IN_SECONDS
    )
    return XaiDeviceCode(
        device_code=device_code,
        user_code=user_code,
        verification_url=verification_url,
        verification_url_complete=payload.verification_uri_complete,
        interval_seconds=interval,
        expires_in_seconds=expires_in,
    )


async def poll_xai_device_token(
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
) -> XaiTokens | XaiDevicePending:
    """Poll the xAI token endpoint once (RFC 8628 §3.4/§3.5).

    ``XaiDevicePending`` covers ``authorization_pending``/``slow_down``;
    ``access_denied`` and ``expired_token`` raise :class:`XaiOAuthError` so the
    caller can stop the poll loop.
    """
    auth_base = (base_url or XAI_AUTH_BASE_URL).rstrip("/")
    url = f"{auth_base}{XAI_TOKEN_PATH}"
    status, data = await _post_xai_form(
        url,
        payload={
            "grant_type": XAI_DEVICE_GRANT_TYPE,
            "device_code": device_code,
            "client_id": client_id or XAI_OAUTH_CLIENT_ID,
        },
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
    )
    try:
        payload = _XaiTokenPayload.model_validate(data)
    except ValidationError:
        logger.warning("xAI token response invalid request_id=%s", get_request_id())
        raise XaiOAuthError("invalid_response", "xAI auth response invalid") from None
    code = payload.error
    if code in ("authorization_pending", "slow_down"):
        return XaiDevicePending(slow_down=code == "slow_down")
    if code is not None:
        raise _xai_error_from_code(code, status_code=status)
    if payload.access_token is None:
        if status >= 400:
            raise _xai_error_from_code("", status_code=status)
        logger.warning("xAI token response missing tokens request_id=%s", get_request_id())
        raise XaiOAuthError("invalid_response", "xAI auth response missing tokens")
    return _parse_tokens(payload, now=now)


async def refresh_xai_tokens(
    *,
    refresh_token: str,
    base_url: str | None = None,
    client_id: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
    now: datetime | None = None,
) -> XaiTokens:
    """Exchange an xAI refresh token for fresh tokens.

    When the response omits ``refresh_token`` the previous refresh token stays
    valid, so it is carried over instead of being dropped.
    """
    if not refresh_token or not refresh_token.strip():
        raise XaiOAuthError("invalid_request", "xAI refresh requires a refresh token")
    auth_base = (base_url or XAI_AUTH_BASE_URL).rstrip("/")
    url = f"{auth_base}{XAI_TOKEN_PATH}"
    status, data = await _post_xai_form(
        url,
        payload={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id or XAI_OAUTH_CLIENT_ID,
        },
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
    )
    try:
        payload = _XaiTokenPayload.model_validate(data)
    except ValidationError:
        logger.warning("xAI token response invalid request_id=%s", get_request_id())
        raise XaiOAuthError("invalid_response", "xAI auth response invalid") from None
    if not 200 <= status < 300 or payload.error is not None:
        raise _xai_error_from_code(payload.error or "", status_code=status)
    if payload.refresh_token is not None and not payload.refresh_token.strip():
        raise XaiOAuthError("invalid_response", "xAI auth response invalid")
    if not payload.access_token or not payload.access_token.strip():
        raise XaiOAuthError("invalid_response", "xAI auth response missing tokens")
    try:
        tokens = _parse_tokens(payload, now=now)
    except OverflowError:
        raise XaiOAuthError("invalid_response", "xAI auth response invalid") from None
    if tokens.refresh_token is None:
        return XaiTokens(
            access_token=tokens.access_token,
            refresh_token=refresh_token,
            expires_at=tokens.expires_at,
            scope=tokens.scope,
            id_token=tokens.id_token,
        )
    return tokens


def _claim_expiry(raw_exp: object) -> datetime | None:
    if isinstance(raw_exp, bool) or raw_exp is None:
        return None
    value: int | float | None = None
    if isinstance(raw_exp, (int, float)):
        value = raw_exp
    elif isinstance(raw_exp, str) and raw_exp.isascii() and raw_exp.isdigit():
        value = int(raw_exp)
    if value is None:
        return None
    try:
        parsed = from_epoch_seconds(value)
    except (OverflowError, OSError, ValueError):
        return None
    return to_utc_naive(parsed) if parsed is not None else None


def _parse_tokens(payload: _XaiTokenPayload, *, now: datetime | None) -> XaiTokens:
    expires_in = payload.expires_in
    expires_at = None
    if expires_in is not None and expires_in > 0:
        moment = now if now is not None else datetime.now(timezone.utc)
        expires_at = to_utc_naive(moment) + timedelta(seconds=expires_in)
    return XaiTokens(
        access_token=payload.access_token or "",
        refresh_token=payload.refresh_token,
        expires_at=expires_at,
        scope=payload.scope,
        id_token=payload.id_token,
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


def _xai_error_from_code(code: str, *, status_code: int | None) -> XaiOAuthError:
    resolved_code = code if code in XAI_OAUTH_ERROR_MESSAGES else _status_error_code(status_code)
    message = XAI_OAUTH_ERROR_MESSAGES.get(resolved_code, XAI_UNKNOWN_ERROR_MESSAGE)
    return XaiOAuthError(resolved_code, message, status_code)


def _status_error_code(status_code: int | None) -> str:
    return f"http_{status_code}" if status_code else "invalid_response"


async def _post_xai_form(
    url: str,
    *,
    payload: dict[str, str],
    timeout_seconds: float | None,
    session: aiohttp.ClientSession | None,
    route: ResolvedUpstreamRoute | None,
    codex_client: CodexClient | None,
    allow_direct_egress: bool,
) -> tuple[int, JsonObject]:
    """POST one form-encoded xAI OAuth exchange over the route or direct egress."""
    encoded = urlencode(payload, quote_via=quote)
    timeout = aiohttp.ClientTimeout(total=timeout_seconds or XAI_OAUTH_TIMEOUT_SECONDS)
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    request_id = get_request_id()
    if request_id:
        headers["x-request-id"] = request_id
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="xAI OAuth exchange",
    )
    if route is not None:
        resp = await _post_via_route(
            url,
            route=route,
            codex_client=codex_client,
            data=encoded,
            headers=headers,
            timeout=timeout_seconds or XAI_OAUTH_TIMEOUT_SECONDS,
            allow_redirects=False,
        )
        return _response_status(resp), await _read_response_json(resp)
    async with lease_http_session(session) as client_session:
        async with _post_xai_request(
            client_session, url, data=encoded, headers=headers, timeout=timeout, allow_redirects=False
        ) as resp:
            return resp.status, await _safe_json(resp)


async def _post_via_route(
    url: str,
    *,
    route: ResolvedUpstreamRoute,
    codex_client: CodexClient | None,
    **kwargs: Any,
) -> Any:
    owns_codex_client = codex_client is None
    active_codex_client = codex_client or CodexClient(create_codex_session())
    try:
        return await active_codex_client.request("POST", url, route=route, **kwargs)
    except CodexTransportError as exc:
        logger.warning(
            "xAI auth transport failure request_id=%s exception_type=%s",
            get_request_id(),
            type(exc).__name__,
        )
        raise XaiOAuthError(XAI_TRANSPORT_ERROR_CODE, XAI_TRANSPORT_ERROR_MESSAGE) from None
    finally:
        if owns_codex_client:
            await active_codex_client.close()


@asynccontextmanager
async def _post_xai_request(
    client_session: aiohttp.ClientSession,
    url: str,
    **kwargs: Any,
) -> AsyncGenerator[aiohttp.ClientResponse]:
    """Post to the xAI auth server, translating transport failures into ``XaiOAuthError``.

    Mirrors the OpenAI auth-client boundary: connection, proxy, TLS, read and
    timeout failures all map to the fixed credential-safe transport error. Only
    the exception class name is logged because transport messages embed the
    target URL and proxy credentials; the raise is unchained so no traceback up
    the stack prints them either.
    """

    try:
        async with client_session.post(url, **kwargs) as resp:
            yield resp
    except (
        aiohttp.ClientError,
        asyncio.TimeoutError,
        ProxyConnectionError,
        ProxyError,
        ProxyTimeoutError,
    ) as exc:
        logger.warning(
            "xAI auth transport failure request_id=%s exception_type=%s",
            get_request_id(),
            type(exc).__name__,
        )
        raise XaiOAuthError(XAI_TRANSPORT_ERROR_CODE, XAI_TRANSPORT_ERROR_MESSAGE) from None


def _response_status(resp: Any) -> int:
    return int(getattr(resp, "status_code", getattr(resp, "status", 0)))


async def _read_response_json(resp: Any) -> JsonObject:
    json_method = getattr(resp, "json", None)
    try:
        if callable(json_method):
            data = json_method()
            if hasattr(data, "__await__"):
                data = await data
        else:
            text = getattr(resp, "text", "")
            data = json.loads(text)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}
