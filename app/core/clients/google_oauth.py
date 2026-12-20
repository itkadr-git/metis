"""Google (Gemini CLI) OAuth client: PKCE authorization-code flow for Gemini accounts.

First isolated Gemini-layer building block. Public facts only, no persistence
and no serving: the installed-app OAuth client id and client secret published
by ``google-gemini/gemini-cli`` (``packages/core/src/code_assist/oauth2.ts`` --
for installed applications Google documents the client secret as public), the
Gemini CLI scope set, Google's authorization/token/userinfo endpoints, the
manual ``codeassist.google.com/authcode`` redirect and the loopback
``127.0.0.1`` redirect shape. Exchanges reuse the shared aiohttp session
(proxy-aware) or a resolved upstream route, and direct egress stays behind the
same ``allow_direct_egress`` opt-in as every other client here.

Every error is a fixed, credential-safe string: server ``error_description``
text, transport exception text and URLs can embed tokens or proxy credentials,
so none of them ever reach an exception message or a log line.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import secrets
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
from app.core.utils.time import to_utc_naive

logger = logging.getLogger(__name__)

# Public Google OAuth facts used by the Gemini CLI (google-gemini/gemini-cli,
# packages/core/src/code_assist/oauth2.ts). The client id/secret pair is an
# installed application; Google documents that the embedded client secret is
# not treated as a secret (see developers.google.com/identity/protocols/oauth2#installed).
# Antigravity uses a different pair and is deliberately out of scope here.
GOOGLE_OAUTH_CLIENT_ID: Final[str] = "681255809395-oo8ft2oprdrnp9e3aqf6av3hmdib135j.apps.googleusercontent.com"
GOOGLE_OAUTH_CLIENT_SECRET: Final[str] = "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"
GOOGLE_OAUTH_SCOPES: Final[tuple[str, ...]] = (
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
)
GOOGLE_OAUTH_SCOPE: Final[str] = " ".join(GOOGLE_OAUTH_SCOPES)

GOOGLE_OAUTH_AUTHORIZATION_URL: Final[str] = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_OAUTH_TOKEN_URL: Final[str] = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL: Final[str] = "https://www.googleapis.com/oauth2/v2/userinfo"

# Manual (no-callback-server) flow: the user copies the authorization code that
# Google shows on this page; the loopback flow binds a local port instead and
# redirects to this path on 127.0.0.1 (no server is built in this module).
GOOGLE_OAUTH_MANUAL_REDIRECT_URI: Final[str] = "https://codeassist.google.com/authcode"
GOOGLE_LOOPBACK_REDIRECT_PATH: Final[str] = "/oauth2callback"

# Total timeout of one Google OAuth HTTP exchange (authorization-code swap,
# refresh, userinfo); fixed like ``OAUTH_TIMEOUT_SECONDS``. Callers may still
# pass an explicit ``timeout_seconds``.
GOOGLE_OAUTH_TIMEOUT_SECONDS: Final[float] = 30.0

# Fixed credential-safe transport failure: aiohttp / proxy / native-egress
# exception text can embed the target URL and proxy credentials, so only the
# exception class name is logged and the message below is the only surface.
GOOGLE_TRANSPORT_ERROR_CODE: Final[str] = "transport_error"
GOOGLE_TRANSPORT_ERROR_MESSAGE: Final[str] = "Could not reach the Google OAuth server; check network/proxy egress"

# Fixed credential-safe messages for known OAuth error codes. Server-provided
# ``error_description`` text is never echoed: it is server-controlled free text
# that could carry token fragments, so the code is matched against this
# allowlist and every message below is a repository constant.
GOOGLE_OAUTH_ERROR_MESSAGES: Final[dict[str, str]] = {
    "access_denied": "Google authorization was denied",
    "invalid_client": "Google OAuth client id was rejected",
    "invalid_grant": "Google authorization code or refresh token was rejected",
    "invalid_request": "Google auth request was rejected",
    "invalid_token": "Google access token was rejected",
    "unauthorized_client": "Google client is not authorized for this grant",
    "unsupported_grant_type": "Google auth request used an unsupported grant type",
}
GOOGLE_UNKNOWN_ERROR_MESSAGE: Final[str] = "Google auth request failed"


class GoogleOAuthError(Exception):
    """One Google OAuth failure with a fixed credential-safe message."""

    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class GoogleTokens:
    access_token: str
    refresh_token: str | None
    # Naive UTC (repo convention); ``None`` when the server omits ``expires_in``.
    expires_at: datetime | None
    scope: str | None


@dataclass(frozen=True, slots=True)
class GoogleUserIdentity:
    """Google account identity from the userinfo endpoint (no tokens)."""

    subject: str | None
    email: str | None
    name: str | None


class _GoogleTokenPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    access_token: StrictStr | None = None
    refresh_token: StrictStr | None = None
    token_type: StrictStr | None = None
    scope: StrictStr | None = None
    expires_in: int | None = None
    error: StrictStr | None = None
    error_description: StrictStr | None = None


class _GoogleUserIdentityPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: StrictStr | None = None
    email: StrictStr | None = None
    name: StrictStr | None = None


def pkce_challenge(verifier: str) -> str:
    """Return the PKCE ``S256`` challenge for a code verifier."""
    digest = hashlib.sha256(verifier.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def generate_pkce_pair() -> tuple[str, str]:
    """Return a ``(code_verifier, code_challenge)`` PKCE S256 pair."""
    verifier = secrets.token_urlsafe(32)
    return verifier, pkce_challenge(verifier)


def generate_state() -> str:
    """Return a random 32-byte hex state value, matching the Gemini CLI shape."""
    return secrets.token_hex(32)


def loopback_redirect_uri(port: int) -> str:
    """Return the loopback redirect URI Google accepts for a local port."""
    if not 1 <= port <= 65535:
        raise ValueError("loopback port must be within 1..65535")
    return f"http://127.0.0.1:{port}{GOOGLE_LOOPBACK_REDIRECT_PATH}"


def build_authorization_url(
    *,
    state: str,
    code_challenge: str,
    redirect_uri: str | None = None,
    scope: str | None = None,
    client_id: str | None = None,
) -> str:
    """Build the Google authorization URL with PKCE S256 and offline access.

    ``redirect_uri`` defaults to the manual ``codeassist.google.com/authcode``
    address; loopback callers pass :func:`loopback_redirect_uri` output. The
    ``state`` and ``code_challenge`` come from :func:`generate_state` and
    :func:`generate_pkce_pair` so the caller can verify both at callback time.
    """
    params = {
        "response_type": "code",
        "client_id": client_id or GOOGLE_OAUTH_CLIENT_ID,
        "redirect_uri": redirect_uri or GOOGLE_OAUTH_MANUAL_REDIRECT_URI,
        "scope": scope or GOOGLE_OAUTH_SCOPE,
        "access_type": "offline",
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    query = urlencode(params, quote_via=quote)
    return f"{GOOGLE_OAUTH_AUTHORIZATION_URL}?{query}"


async def exchange_google_authorization_code(
    *,
    code: str,
    code_verifier: str,
    redirect_uri: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
    now: datetime | None = None,
) -> GoogleTokens:
    """Swap an authorization code (plus PKCE verifier) for Google tokens."""
    if not code:
        raise GoogleOAuthError("invalid_request", "Google authorization exchange requires an authorization code")
    if not code_verifier:
        raise GoogleOAuthError("invalid_request", "Google authorization exchange requires a PKCE code verifier")
    status, data = await _send_google_form(
        GOOGLE_OAUTH_TOKEN_URL,
        payload={
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": code_verifier,
            "client_id": GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": GOOGLE_OAUTH_CLIENT_SECRET,
            "redirect_uri": redirect_uri or GOOGLE_OAUTH_MANUAL_REDIRECT_URI,
        },
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
    )
    return _token_result(data, status_code=status, now=now)


async def refresh_google_tokens(
    *,
    refresh_token: str,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
    now: datetime | None = None,
) -> GoogleTokens:
    """Exchange a Google refresh token for fresh tokens.

    When the response omits ``refresh_token`` the previous refresh token stays
    valid, so it is carried over instead of being dropped.
    """
    if not refresh_token:
        raise GoogleOAuthError("invalid_request", "Google refresh requires a refresh token")
    status, data = await _send_google_form(
        GOOGLE_OAUTH_TOKEN_URL,
        payload={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": GOOGLE_OAUTH_CLIENT_SECRET,
        },
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
    )
    tokens = _token_result(data, status_code=status, now=now)
    if tokens.refresh_token is None:
        return GoogleTokens(
            access_token=tokens.access_token,
            refresh_token=refresh_token,
            expires_at=tokens.expires_at,
            scope=tokens.scope,
        )
    return tokens


async def fetch_google_user_identity(
    *,
    access_token: str,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> GoogleUserIdentity:
    """Read the Google account identity from the userinfo endpoint.

    Returns identity strings only -- never the access token. A rejected token
    surfaces as ``invalid_token`` with a fixed message.
    """
    if not access_token:
        raise GoogleOAuthError("invalid_request", "Google userinfo requires an access token")
    url = GOOGLE_USERINFO_URL
    headers = {"Authorization": f"Bearer {access_token}"}
    request_id = get_request_id()
    if request_id:
        headers["x-request-id"] = request_id
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="Google userinfo exchange",
    )
    if route is not None:
        resp = await _send_via_route(
            "GET",
            url,
            route=route,
            codex_client=codex_client,
            headers=headers,
            timeout=timeout_seconds or GOOGLE_OAUTH_TIMEOUT_SECONDS,
        )
        status, data = _response_status(resp), await _read_response_json(resp)
    else:
        timeout = aiohttp.ClientTimeout(total=timeout_seconds or GOOGLE_OAUTH_TIMEOUT_SECONDS)
        async with lease_http_session(session) as client_session:
            async with _google_request(client_session, "GET", url, headers=headers, timeout=timeout) as resp:
                status = resp.status
                data = await _safe_json(resp)
    if status >= 400:
        raise _google_error_from_code(_extract_error_code(data) or "", status_code=status)
    try:
        payload = _GoogleUserIdentityPayload.model_validate(data)
    except ValidationError:
        logger.warning("Google userinfo response invalid request_id=%s", get_request_id())
        raise GoogleOAuthError("invalid_response", "Google userinfo response invalid") from None
    if payload.id is None and payload.email is None:
        logger.warning("Google userinfo response missing identity request_id=%s", get_request_id())
        raise GoogleOAuthError("invalid_response", "Google userinfo response missing identity")
    return GoogleUserIdentity(subject=payload.id, email=payload.email, name=payload.name)


def _token_result(data: JsonObject, *, status_code: int, now: datetime | None) -> GoogleTokens:
    if status_code >= 400:
        # Google error bodies vary (flat OAuth codes, nested error objects,
        # HTML from fronting proxies): reduce whatever is there to the
        # allowlisted code or the status-derived code with a fixed message.
        code = _extract_error_code(data) if isinstance(data, dict) else None
        raise _google_error_from_code(code or "", status_code=status_code)
    if not isinstance(data, dict):
        logger.warning("Google token response invalid request_id=%s", get_request_id())
        raise GoogleOAuthError("invalid_response", "Google auth response invalid")
    try:
        payload = _GoogleTokenPayload.model_validate(data)
    except ValidationError:
        logger.warning("Google token response invalid request_id=%s", get_request_id())
        raise GoogleOAuthError("invalid_response", "Google auth response invalid") from None
    if payload.error is not None:
        raise _google_error_from_code(payload.error, status_code=status_code)
    if payload.access_token is None:
        logger.warning("Google token response missing tokens request_id=%s", get_request_id())
        raise GoogleOAuthError("invalid_response", "Google auth response missing tokens")
    expires_in = payload.expires_in
    expires_at = None
    if expires_in is not None and expires_in > 0:
        moment = now if now is not None else datetime.now(timezone.utc)
        expires_at = to_utc_naive(moment) + timedelta(seconds=expires_in)
    return GoogleTokens(
        access_token=payload.access_token,
        refresh_token=payload.refresh_token,
        expires_at=expires_at,
        scope=payload.scope,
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


def _google_error_from_code(code: str, *, status_code: int | None) -> GoogleOAuthError:
    resolved_code = code if code in GOOGLE_OAUTH_ERROR_MESSAGES else _status_error_code(status_code)
    message = GOOGLE_OAUTH_ERROR_MESSAGES.get(resolved_code, GOOGLE_UNKNOWN_ERROR_MESSAGE)
    return GoogleOAuthError(resolved_code, message, status_code)


def _status_error_code(status_code: int | None) -> str:
    return f"http_{status_code}" if status_code else "invalid_response"


async def _send_google_form(
    url: str,
    *,
    payload: dict[str, str],
    timeout_seconds: float | None,
    session: aiohttp.ClientSession | None,
    route: ResolvedUpstreamRoute | None,
    codex_client: CodexClient | None,
    allow_direct_egress: bool,
) -> tuple[int, JsonObject]:
    """POST one form-encoded Google OAuth exchange over the route or direct egress."""
    encoded = urlencode(payload, quote_via=quote)
    timeout = aiohttp.ClientTimeout(total=timeout_seconds or GOOGLE_OAUTH_TIMEOUT_SECONDS)
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    request_id = get_request_id()
    if request_id:
        headers["x-request-id"] = request_id
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="Google OAuth exchange",
    )
    if route is not None:
        resp = await _send_via_route(
            "POST",
            url,
            route=route,
            codex_client=codex_client,
            data=encoded,
            headers=headers,
            timeout=timeout_seconds or GOOGLE_OAUTH_TIMEOUT_SECONDS,
        )
        return _response_status(resp), await _read_response_json(resp)
    async with lease_http_session(session) as client_session:
        async with _google_request(client_session, "POST", url, data=encoded, headers=headers, timeout=timeout) as resp:
            return resp.status, await _safe_json(resp)


async def _send_via_route(
    method: str,
    url: str,
    *,
    route: ResolvedUpstreamRoute,
    codex_client: CodexClient | None,
    **kwargs: Any,
) -> Any:
    owns_codex_client = codex_client is None
    active_codex_client = codex_client or CodexClient(create_codex_session())
    try:
        return await active_codex_client.request(method, url, route=route, **kwargs)
    except CodexTransportError as exc:
        logger.warning(
            "Google auth transport failure request_id=%s exception_type=%s",
            get_request_id(),
            type(exc).__name__,
        )
        raise GoogleOAuthError(GOOGLE_TRANSPORT_ERROR_CODE, GOOGLE_TRANSPORT_ERROR_MESSAGE) from None
    finally:
        if owns_codex_client:
            await active_codex_client.close()


@asynccontextmanager
async def _google_request(
    client_session: aiohttp.ClientSession,
    method: str,
    url: str,
    **kwargs: Any,
) -> AsyncGenerator[aiohttp.ClientResponse]:
    """Call Google's OAuth endpoints, translating transport failures.

    Mirrors the OpenAI auth-client boundary: connection, proxy, TLS, read and
    timeout failures all map to the fixed credential-safe transport error. Only
    the exception class name is logged because transport messages embed the
    target URL and proxy credentials; the raise is unchained so no traceback up
    the stack prints them either.
    """

    try:
        async with client_session.request(method, url, **kwargs) as resp:
            yield resp
    except (
        aiohttp.ClientError,
        asyncio.TimeoutError,
        ProxyConnectionError,
        ProxyError,
        ProxyTimeoutError,
    ) as exc:
        logger.warning(
            "Google auth transport failure request_id=%s exception_type=%s",
            get_request_id(),
            type(exc).__name__,
        )
        raise GoogleOAuthError(GOOGLE_TRANSPORT_ERROR_CODE, GOOGLE_TRANSPORT_ERROR_MESSAGE) from None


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
