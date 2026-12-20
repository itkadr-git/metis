"""Isolated Cursor auth/usage client.

This module owns the three Cursor upstream exchanges the product needs before
any Cursor integration work: exchanging a Cursor API key for an access token,
refreshing Cursor IDE tokens, and reading the current billing-period usage
snapshot from the Cursor dashboard service. It deliberately serves no model
requests and touches no account storage or routing state; request serving for
the Cursor provider remains an unimplemented, separate change.

The endpoints and payload contracts encoded here are public integration facts
verified against Cursor's published documentation (`POST
https://api2.cursor.sh/auth/exchange_user_api_key` with a Bearer API key) and
against published references for the Auth0 refresh grant and the Connect-RPC
dashboard service. No live Cursor account was used to derive them, and this
client implements no inference and bypasses no Cursor restriction.

Credential safety: token values are never logged. Transport failures map to a
fixed, credential-free message (aiohttp and proxy exception text can embed
URLs and proxy credentials), upstream error text is never carried in a
message (a buggy or hostile endpoint could echo credential values), and only
known Connect/OAuth protocol error codes pass through as the typed code.

Response safety: every response body read is bounded by
``CURSOR_MAX_RESPONSE_BYTES``; an oversized body fails as an invalid response
instead of consuming unbounded memory.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal
from urllib.parse import urlencode

import aiohttp
from aiohttp_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.clients.codex import (
    CodexClient,
    CodexTransportError,
    create_codex_session,
    require_route_or_direct_egress_opt_in,
)
from app.core.clients.http import lease_http_session
from app.core.types import JsonObject, JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.request_id import get_request_id
from app.core.utils.time import from_epoch_seconds, to_utc_naive

logger = logging.getLogger(__name__)

# Public Cursor API host serving both the auth endpoints and the Connect-RPC
# dashboard service.
CURSOR_API_BASE_URL: Final[str] = "https://api2.cursor.sh"
# Connect-RPC protocol version for the JSON-over-HTTP envelope.
CURSOR_CONNECT_PROTOCOL_VERSION: Final[str] = "1"
# Public (documented, non-secret) Cursor application OAuth client id used by
# the IDE refresh grant.
CURSOR_OAUTH_CLIENT_ID: Final[str] = "KbZUR41cY7W6zRSdpSUJ7I7mLYBKOCmB"

EXCHANGE_USER_API_KEY_PATH: Final[str] = "/auth/exchange_user_api_key"
OAUTH_TOKEN_PATH: Final[str] = "/oauth/token"
CURRENT_PERIOD_USAGE_PATH: Final[str] = "/aiserver.v1.DashboardService/GetCurrentPeriodUsage"

# --- Deep-control sign-in handshake -------------------------------------------
#
# The supported automated Cursor sign-in is the CLI's "deep control" login:
# the browser opens the login URL carrying a PKCE S256 challenge and a request
# uuid, the user signs in and approves on the Cursor login page, and the
# tokens are released through a bounded poll that presents the matching PKCE
# verifier and uuid. No authorization code ever travels through a
# custom-scheme redirect, so a plain login browser completes the whole flow.
# The endpoints and answer shapes follow the public CLI implementations of
# this handshake; they are not formally documented upstream, and every
# deviation surfaces as a fixed credential-safe failure instead of a guess.

# Public Cursor login host serving the browser-facing sign-in page.
CURSOR_LOGIN_BASE_URL: Final[str] = "https://cursor.com"
# The browser-facing login path on the login host.
LOGIN_DEEP_CONTROL_PATH: Final[str] = "/loginDeepControl"
# The token-release poll path on the API host.
LOGIN_POLL_PATH: Final[str] = "/auth/poll"
# The deep-control login keeps the established public Cursor application id
# used by the existing refresh grant (`refresh_ide_token`). The CLI-shaped
# `redirectTarget=cli` only controls the portal's completion behavior.
CURSOR_LOGIN_CLIENT_ID: Final[str] = CURSOR_OAUTH_CLIENT_ID
# Fixed credential-safe failure for a poll the upstream rejects definitively
# (unknown or expired request uuid, denied approval): it never echoes the
# uuid or the verifier and never carries upstream response text.
LOGIN_POLL_REJECTED_MESSAGE: Final[str] = "Cursor login request was rejected or expired; start a new sign-in"

# Total timeout of one Cursor HTTP exchange; fixed like the OAuth and usage
# clients (PRINCIPLES.md P2). Callers may still pass ``timeout_seconds``.
CURSOR_TIMEOUT_SECONDS: Final[float] = 15.0
# Token and usage payloads are small JSON documents; anything larger is
# rejected instead of read unbounded.
CURSOR_MAX_RESPONSE_BYTES: Final[int] = 1_048_576
# Fixed credential-free transport error. aiohttp, SOCKS, and proxy exception
# messages can embed the target URL and proxy credentials, so the exception
# text is never echoed (mirrors the OAuth client's transport boundary).
CURSOR_TRANSPORT_ERROR_CODE: Final[str] = "transport_error"
CURSOR_TRANSPORT_ERROR_MESSAGE: Final[str] = "Could not reach the Cursor API; check network/proxy egress"

INVALID_RESPONSE_CODE: Final[str] = "invalid_response"

# Upstream error codes pass through only when they match a known protocol
# identifier. The code field is upstream-controlled, so an allowlist keeps a
# buggy or hostile endpoint from turning it into a channel for echoed
# credential text; anything else degrades to ``http_<status>``.
_CONNECT_PROTOCOL_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "aborted",
        "already_exists",
        "canceled",
        "data_loss",
        "deadline_exceeded",
        "failed_precondition",
        "internal",
        "invalid_argument",
        "not_found",
        "out_of_range",
        "permission_denied",
        "resource_exhausted",
        "unauthenticated",
        "unavailable",
        "unknown",
        "unimplemented",
    }
)
_OAUTH_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "access_denied",
        "authorization_pending",
        "expired_token",
        "insufficient_scope",
        "invalid_client",
        "invalid_grant",
        "invalid_request",
        "invalid_scope",
        "invalid_token",
        "server_error",
        "slow_down",
        "temporarily_unavailable",
        "unauthorized_client",
        "unsupported_grant_type",
    }
)
_KNOWN_ERROR_CODES: Final[frozenset[str]] = _CONNECT_PROTOCOL_ERROR_CODES | _OAUTH_ERROR_CODES


class CursorClientError(Exception):
    """Credential-safe failure of one Cursor auth/usage exchange.

    ``message`` is a fixed, operation-specific client-side string; upstream
    text is never carried, so it cannot echo credential values. ``code`` is
    the upstream error code only when it matches a known Connect or OAuth
    protocol code, else ``http_<status>``. ``status_code`` preserves the HTTP
    status.
    """

    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class CursorExchangeResult:
    """Access token obtained by exchanging a Cursor API key."""

    access_token: str


@dataclass(frozen=True, slots=True)
class CursorTokenRefreshResult:
    """Cursor IDE token refresh outcome.

    ``should_logout`` is the upstream ``shouldLogout`` flag: ``True`` means the
    refresh token is invalid or expired upstream and the caller must force
    reauthentication instead of retrying.
    """

    access_token: str
    id_token: str
    should_logout: bool


@dataclass(frozen=True, slots=True)
class CursorLoginTokens:
    """Tokens released by one completed deep-control login.

    ``refresh_token`` is the durable credential the documented refresh grant
    renews; ``id_token`` stays absent when upstream releases none.
    """

    access_token: str
    refresh_token: str
    id_token: str | None = None


@dataclass(frozen=True, slots=True)
class CursorLoginPoll:
    """One bounded token-release poll answer.

    ``pending`` — the browser has not approved the login yet; ``rate_limited``
    — upstream asked to slow down and the caller should keep polling later;
    ``success`` — carries the released tokens.
    """

    status: Literal["pending", "rate_limited", "success"]
    tokens: CursorLoginTokens | None = None


@dataclass(frozen=True, slots=True)
class CursorAccountClaims:
    """Identity claims decoded (unverified) from a Cursor session JWT.

    Identity-only helper result: claim strings and expiry, never the token
    itself. Malformed tokens yield empty claims.
    """

    subject: str | None
    email: str | None
    name: str | None
    expires_at: datetime | None


class CursorPlanUsage(BaseModel):
    """Plan usage block of ``GetCurrentPeriodUsage`` (amounts in cents)."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    total_spend_cents: int | None = Field(default=None, alias="totalSpend")
    included_spend_cents: int | None = Field(default=None, alias="includedSpend")
    bonus_spend_cents: int | None = Field(default=None, alias="bonusSpend")
    remaining_cents: int | None = Field(default=None, alias="remaining")
    limit_cents: int | None = Field(default=None, alias="limit")
    auto_percent_used: float | None = Field(default=None, alias="autoPercentUsed")
    api_percent_used: float | None = Field(default=None, alias="apiPercentUsed")
    total_percent_used: float | None = Field(default=None, alias="totalPercentUsed")


class CursorSpendLimitUsage(BaseModel):
    """On-demand spend-limit block of ``GetCurrentPeriodUsage`` (cents)."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    total_spend_cents: int | None = Field(default=None, alias="totalSpend")
    pooled_limit_cents: int | None = Field(default=None, alias="pooledLimit")
    pooled_used_cents: int | None = Field(default=None, alias="pooledUsed")
    pooled_remaining_cents: int | None = Field(default=None, alias="pooledRemaining")
    individual_limit_cents: int | None = Field(default=None, alias="individualLimit")
    individual_used_cents: int | None = Field(default=None, alias="individualUsed")
    individual_remaining_cents: int | None = Field(default=None, alias="individualRemaining")
    limit_type: str | None = Field(default=None, alias="limitType")


@dataclass(frozen=True, slots=True)
class CursorUsageSnapshot:
    """Parsed current-period usage snapshot for one Cursor account.

    Billing cycle bounds are unix milliseconds as delivered by upstream
    (numbers or numeric strings); amounts are integer cents. Missing optional
    fields stay ``None`` instead of being fabricated.
    """

    billing_cycle_start_ms: int | None
    billing_cycle_end_ms: int | None
    plan_usage: CursorPlanUsage
    spend_limit_usage: CursorSpendLimitUsage | None
    enabled: bool | None
    display_message: str | None


@dataclass(frozen=True, slots=True)
class _UpstreamOutcome:
    """Bounded read of one Cursor HTTP exchange."""

    status: int
    payload: JsonObject | None
    truncated: bool


async def exchange_user_api_key(
    api_key: str,
    *,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> CursorExchangeResult:
    """Exchange a Cursor API key (``crsr_...``) for a short-lived access token.

    POSTs an empty JSON object to ``<base>/auth/exchange_user_api_key`` with
    the API key as the Bearer credential and the Connect protocol header, and
    returns the response's ``accessToken``. There is deliberately no retry:
    the POST carries a credential, and replaying an ambiguous exchange is
    worse than reporting the failure.
    """
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="Cursor API key exchange",
    )
    outcome = await _post_and_read(
        _cursor_url(EXCHANGE_USER_API_KEY_PATH, base_url),
        operation="api key exchange",
        headers=_connect_json_headers(api_key),
        body={},
        timeout_seconds=timeout_seconds or CURSOR_TIMEOUT_SECONDS,
        route=route,
        codex_client=codex_client,
        session=session,
    )
    if outcome.truncated:
        raise _response_too_large(outcome.status)
    if outcome.status >= 400:
        raise _error_from_outcome(outcome, fallback=f"Cursor API key exchange failed ({outcome.status})")
    access_token = outcome.payload.get("accessToken") if outcome.payload is not None else None
    if not isinstance(access_token, str) or not access_token:
        logger.warning("Cursor API key exchange response invalid request_id=%s", get_request_id())
        raise CursorClientError(
            INVALID_RESPONSE_CODE,
            "Cursor API key exchange response missing accessToken",
            outcome.status,
        )
    return CursorExchangeResult(access_token=access_token)


async def refresh_ide_token(
    refresh_token: str,
    *,
    client_id: str | None = None,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> CursorTokenRefreshResult:
    """Refresh a Cursor IDE token with the documented refresh grant.

    POSTs ``grant_type=refresh_token`` with the fixed public client id to
    ``<base>/oauth/token``. A response with ``shouldLogout: true`` reports the
    refresh token as invalid/expired upstream: the result carries
    ``should_logout=True`` so the caller can force reauthentication, and is
    not treated as a client error. A logged-in response without an access
    token fails as an invalid response.
    """
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="Cursor IDE token refresh",
    )
    body = {
        "grant_type": "refresh_token",
        "client_id": client_id or CURSOR_OAUTH_CLIENT_ID,
        "refresh_token": refresh_token,
    }
    outcome = await _post_and_read(
        _cursor_url(OAUTH_TOKEN_PATH, base_url),
        operation="IDE token refresh",
        headers=_json_headers(),
        body=body,
        timeout_seconds=timeout_seconds or CURSOR_TIMEOUT_SECONDS,
        route=route,
        codex_client=codex_client,
        session=session,
    )
    if outcome.truncated:
        raise _response_too_large(outcome.status)
    if outcome.status >= 400:
        raise _error_from_outcome(outcome, fallback=f"Cursor token refresh failed ({outcome.status})")
    payload = outcome.payload
    if payload is None:
        logger.warning("Cursor token refresh response invalid request_id=%s", get_request_id())
        raise CursorClientError(INVALID_RESPONSE_CODE, "Cursor token refresh response invalid", outcome.status)
    access_token = payload.get("access_token")
    id_token = payload.get("id_token")
    should_logout = payload.get("shouldLogout") is True
    result = CursorTokenRefreshResult(
        access_token=access_token if isinstance(access_token, str) else "",
        id_token=id_token if isinstance(id_token, str) else "",
        should_logout=should_logout,
    )
    if not result.should_logout and not result.access_token:
        logger.warning("Cursor token refresh response invalid request_id=%s", get_request_id())
        raise CursorClientError(
            INVALID_RESPONSE_CODE,
            "Cursor token refresh response missing access_token",
            outcome.status,
        )
    return result


async def fetch_current_period_usage(
    access_token: str,
    *,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> CursorUsageSnapshot:
    """Fetch the current billing-period usage from the Cursor dashboard service.

    POSTs an empty JSON object to the ``DashboardService/GetCurrentPeriodUsage``
    Connect-RPC endpoint with the access token as the Bearer credential, and
    parses the response into a :class:`CursorUsageSnapshot`. A 200 response
    whose ``planUsage`` block is missing or malformed fails as an invalid
    response; unknown fields are ignored.
    """
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="Cursor usage fetch",
    )
    outcome = await _post_and_read(
        _cursor_url(CURRENT_PERIOD_USAGE_PATH, base_url),
        operation="usage fetch",
        headers=_connect_json_headers(access_token),
        body={},
        timeout_seconds=timeout_seconds or CURSOR_TIMEOUT_SECONDS,
        route=route,
        codex_client=codex_client,
        session=session,
    )
    if outcome.truncated:
        raise _response_too_large(outcome.status)
    if outcome.status >= 400:
        raise _error_from_outcome(outcome, fallback=f"Cursor usage fetch failed ({outcome.status})")
    payload = outcome.payload
    if payload is None:
        logger.warning("Cursor usage response invalid request_id=%s", get_request_id())
        raise CursorClientError(INVALID_RESPONSE_CODE, "Cursor usage response invalid", outcome.status)
    plan_usage = _parse_usage_block(payload, "planUsage", CursorPlanUsage)
    spend_limit_usage: CursorSpendLimitUsage | None = None
    if payload.get("spendLimitUsage") is not None:
        spend_limit_usage = _parse_usage_block(payload, "spendLimitUsage", CursorSpendLimitUsage)
    enabled = payload.get("enabled")
    display_message = payload.get("displayMessage")
    return CursorUsageSnapshot(
        billing_cycle_start_ms=_parse_epoch_ms(payload.get("billingCycleStart")),
        billing_cycle_end_ms=_parse_epoch_ms(payload.get("billingCycleEnd")),
        plan_usage=plan_usage,
        spend_limit_usage=spend_limit_usage,
        enabled=enabled if isinstance(enabled, bool) else None,
        display_message=display_message if isinstance(display_message, str) else None,
    )


def build_login_deep_control_url(
    code_challenge: str,
    request_uuid: str,
    *,
    base_url: str | None = None,
) -> str:
    """Build the deep-control login URL for one PKCE challenge and request uuid.

    Pure URL construction: nothing here performs I/O. ``mode=login`` with
    ``redirectTarget=cli`` selects the CLI login handshake whose tokens are
    released through :func:`poll_login_session` instead of a custom-scheme
    redirect, so a plain login browser can carry the whole sign-in.
    """

    if not code_challenge.strip():
        raise ValueError("login URL requires a PKCE code challenge")
    if not request_uuid.strip():
        raise ValueError("login URL requires a request uuid")
    query = urlencode(
        {
            "challenge": code_challenge,
            "uuid": request_uuid,
            "mode": "login",
            "redirectTarget": "cli",
        }
    )
    return f"{(base_url or CURSOR_LOGIN_BASE_URL).rstrip('/')}{LOGIN_DEEP_CONTROL_PATH}?{query}"


def extract_cursor_account_claims(token: str) -> CursorAccountClaims:
    """Extract account claims from a Cursor session JWT (unverified decode).

    Identity-only helper mirroring the xAI client's: returns claim strings and
    expiry, never the token itself. Malformed tokens yield empty claims, and
    nothing here logs.
    """

    try:
        parts = token.split(".")
        if len(parts) < 2:
            return CursorAccountClaims(subject=None, email=None, name=None, expires_at=None)
        payload = parts[1]
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if not isinstance(data, dict):
            return CursorAccountClaims(subject=None, email=None, name=None, expires_at=None)
    except Exception:
        return CursorAccountClaims(subject=None, email=None, name=None, expires_at=None)
    raw_subject = data.get("sub")
    raw_email = data.get("email")
    raw_name = data.get("name")
    return CursorAccountClaims(
        subject=raw_subject if isinstance(raw_subject, str) and raw_subject else None,
        email=raw_email if isinstance(raw_email, str) and raw_email else None,
        name=raw_name if isinstance(raw_name, str) and raw_name else None,
        expires_at=_claim_expiry(data.get("exp")),
    )


def _claim_expiry(raw_exp: object) -> datetime | None:
    """Parse a JWT unix-seconds ``exp`` claim into the stored UTC-naive shape."""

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


async def poll_login_session(
    request_uuid: str,
    code_verifier: str,
    *,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> CursorLoginPoll:
    """Run ONE bounded token-release poll of the deep-control login.

    GETs ``<api>/auth/poll`` with the request uuid and the PKCE verifier as
    the query. ``404`` means the browser has not approved yet (``pending``);
    ``429`` asks to slow down (``rate_limited``); ``200`` releases the tokens
    (``success``). The definitive rejections the public CLI clients observe
    (400/401/403/410) and every other failure raise
    :class:`CursorClientError`, so the caller decides between retrying with
    its own transient budget and failing the login. The URL (which carries
    the verifier) is never logged: transport failures surface through the
    fixed credential-free message.
    """

    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="Cursor login poll",
    )
    if not request_uuid.strip():
        raise ValueError("login poll requires a request uuid")
    if not code_verifier.strip():
        raise ValueError("login poll requires a PKCE code verifier")
    query = urlencode({"uuid": request_uuid, "verifier": code_verifier})
    url = f"{_cursor_url(LOGIN_POLL_PATH, base_url)}?{query}"
    outcome = await _get_and_read(
        url,
        operation="login poll",
        timeout_seconds=timeout_seconds or CURSOR_TIMEOUT_SECONDS,
        route=route,
        codex_client=codex_client,
        session=session,
    )
    if outcome.truncated:
        raise _response_too_large(outcome.status)
    if outcome.status == 404:
        return CursorLoginPoll(status="pending")
    if outcome.status == 429:
        return CursorLoginPoll(status="rate_limited")
    if outcome.status >= 400:
        raise _error_from_outcome(outcome, fallback=LOGIN_POLL_REJECTED_MESSAGE)
    payload = outcome.payload
    if payload is None:
        logger.warning("Cursor login poll response invalid request_id=%s", get_request_id())
        raise CursorClientError(INVALID_RESPONSE_CODE, "Cursor login poll response invalid", outcome.status)
    access_token = payload.get("accessToken")
    refresh_token = payload.get("refreshToken")
    id_token = payload.get("idToken")
    if not isinstance(access_token, str) or not access_token or not isinstance(refresh_token, str) or not refresh_token:
        logger.warning("Cursor login poll response invalid request_id=%s", get_request_id())
        raise CursorClientError(INVALID_RESPONSE_CODE, "Cursor login poll response missing tokens", outcome.status)
    return CursorLoginPoll(
        status="success",
        tokens=CursorLoginTokens(
            access_token=access_token,
            refresh_token=refresh_token,
            id_token=id_token if isinstance(id_token, str) and id_token else None,
        ),
    )


def _cursor_url(path: str, base_url: str | None) -> str:
    return f"{(base_url or CURSOR_API_BASE_URL).rstrip('/')}{path}"


def _connect_json_headers(bearer_credential: str) -> dict[str, str]:
    """Headers for a Bearer-authenticated Connect-RPC JSON call."""
    headers = _json_headers()
    headers["Authorization"] = f"Bearer {bearer_credential}"
    headers["Connect-Protocol-Version"] = CURSOR_CONNECT_PROTOCOL_VERSION
    return headers


def _json_headers() -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    request_id = get_request_id()
    if request_id:
        headers["x-request-id"] = request_id
    return headers


async def _post_and_read(
    url: str,
    *,
    operation: str,
    headers: dict[str, str],
    body: dict[str, str],
    timeout_seconds: float,
    route: ResolvedUpstreamRoute | None,
    codex_client: CodexClient | None,
    session: aiohttp.ClientSession | None,
) -> _UpstreamOutcome:
    """POST the JSON body and read a bounded response through one transport."""
    return await _request_and_read(
        "POST",
        url,
        operation=operation,
        headers=headers,
        body=body,
        timeout_seconds=timeout_seconds,
        route=route,
        codex_client=codex_client,
        session=session,
    )


async def _get_and_read(
    url: str,
    *,
    operation: str,
    timeout_seconds: float,
    route: ResolvedUpstreamRoute | None,
    codex_client: CodexClient | None,
    session: aiohttp.ClientSession | None,
) -> _UpstreamOutcome:
    """GET and read a bounded response through one transport."""
    return await _request_and_read(
        "GET",
        url,
        operation=operation,
        headers=_poll_headers(),
        body=None,
        timeout_seconds=timeout_seconds,
        route=route,
        codex_client=codex_client,
        session=session,
    )


async def _request_and_read(
    method: str,
    url: str,
    *,
    operation: str,
    headers: dict[str, str],
    body: dict[str, str] | None,
    timeout_seconds: float,
    route: ResolvedUpstreamRoute | None,
    codex_client: CodexClient | None,
    session: aiohttp.ClientSession | None,
) -> _UpstreamOutcome:
    """Run one bounded request through the direct or the routed transport."""
    if route is not None:
        return await _request_via_route(
            method,
            url,
            route=route,
            codex_client=codex_client,
            operation=operation,
            headers=headers,
            body=body,
            timeout_seconds=timeout_seconds,
        )
    return await _request_direct(
        method,
        url,
        session=session,
        operation=operation,
        headers=headers,
        body=body,
        timeout_seconds=timeout_seconds,
    )


async def _request_direct(
    method: str,
    url: str,
    *,
    session: aiohttp.ClientSession | None,
    operation: str,
    headers: dict[str, str],
    body: dict[str, str] | None,
    timeout_seconds: float,
) -> _UpstreamOutcome:
    """Direct-egress request over the shared outbound session.

    Uses the shared session lease (environment/SOCKS proxy policy included).
    Transport failures map to the fixed credential-free message and are
    logged by exception type only, never by text.
    """
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    try:
        async with lease_http_session(session) as client_session:
            if method == "POST":
                outcome_ctx = client_session.post(url, headers=headers, json=body, timeout=timeout)
            else:
                outcome_ctx = client_session.get(url, headers=headers, timeout=timeout)
            async with outcome_ctx as resp:
                return await _read_outcome(resp)
    except (
        aiohttp.ClientError,
        asyncio.TimeoutError,
        ProxyConnectionError,
        ProxyError,
        ProxyTimeoutError,
    ) as exc:
        logger.warning(
            "Cursor %s transport failure request_id=%s exception_type=%s",
            operation,
            get_request_id(),
            type(exc).__name__,
        )
        # Unchained so no traceback logged further up prints transport text
        # that can embed the target URL or proxy credentials.
        raise CursorClientError(CURSOR_TRANSPORT_ERROR_CODE, CURSOR_TRANSPORT_ERROR_MESSAGE) from None


async def _request_via_route(
    method: str,
    url: str,
    *,
    route: ResolvedUpstreamRoute,
    codex_client: CodexClient | None,
    operation: str,
    headers: dict[str, str],
    body: dict[str, str] | None,
    timeout_seconds: float,
) -> _UpstreamOutcome:
    """Routed request through the resolved upstream proxy route.

    Reuses the shared route transport (native egress or proxy session) the
    OAuth client uses, so routed Cursor traffic follows the same endpoint
    fallback and sanitization policy. A supplied ``codex_client`` stays owned
    by the caller; a constructed one is closed here.
    """
    owns_codex_client = codex_client is None
    active_codex_client = codex_client or CodexClient(create_codex_session())
    request_kwargs: dict[str, Any] = {"headers": headers, "timeout": timeout_seconds}
    if body is not None:
        request_kwargs["json"] = body
    try:
        resp = await active_codex_client.request(method, url, route=route, **request_kwargs)
    except CodexTransportError as exc:
        logger.warning(
            "Cursor %s transport failure request_id=%s exception_type=%s",
            operation,
            get_request_id(),
            type(exc).__name__,
        )
        raise CursorClientError(CURSOR_TRANSPORT_ERROR_CODE, CURSOR_TRANSPORT_ERROR_MESSAGE) from None
    finally:
        if owns_codex_client:
            close = getattr(active_codex_client, "close", None)
            if callable(close):
                await close()
    return await _read_outcome(resp)


def _poll_headers() -> dict[str, str]:
    headers = {"Accept": "application/json"}
    request_id = get_request_id()
    if request_id:
        headers["x-request-id"] = request_id
    return headers


async def _read_outcome(resp: Any) -> _UpstreamOutcome:
    """Read one response body bounded by ``CURSOR_MAX_RESPONSE_BYTES``."""
    text, truncated = await _read_body(resp, max_bytes=CURSOR_MAX_RESPONSE_BYTES)
    payload = None if truncated else _parse_json_body(text)
    return _UpstreamOutcome(status=_response_status(resp), payload=payload, truncated=truncated)


async def _read_body(resp: Any, *, max_bytes: int) -> tuple[str, bool]:
    """Read a response body capped at ``max_bytes`` bytes.

    Handles the aiohttp streaming response (bounded ``content.read``), the
    buffered route-transport response (``content`` bytes), and generic duck
    types with ``read()``/``text()``. Returns the decoded text and whether
    the cap cut the body short.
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
        text = getattr(resp, "text", "")
        text_value = text() if callable(text) else text
        if hasattr(text_value, "__await__"):
            text_value = await text_value
        return str(text_value), False
    truncated = len(raw) > max_bytes
    return raw[:max_bytes].decode("utf-8", errors="replace"), truncated


def _response_status(resp: Any) -> int:
    return int(getattr(resp, "status_code", getattr(resp, "status", 0)))


def _parse_json_body(text: str) -> JsonObject | None:
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _parse_usage_block(
    payload: JsonObject,
    key: str,
    model: type[CursorPlanUsage] | type[CursorSpendLimitUsage],
) -> Any:
    block = payload.get(key)
    if not isinstance(block, Mapping):
        logger.warning("Cursor usage payload missing %s request_id=%s", key, get_request_id())
        raise CursorClientError(INVALID_RESPONSE_CODE, f"Cursor usage response missing {key}")
    try:
        return model.model_validate(dict(block))
    except ValidationError as exc:
        logger.warning("Cursor usage payload invalid request_id=%s", get_request_id())
        raise CursorClientError(INVALID_RESPONSE_CODE, "Cursor usage payload invalid") from exc


def _parse_epoch_ms(value: JsonValue | None) -> int | None:
    """Parse an upstream unix-millisecond field (number or numeric string)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, str):
            return int(value)
        if isinstance(value, (int, float)):
            return int(value)
    except (TypeError, ValueError):
        return None
    return None


def _error_from_outcome(outcome: _UpstreamOutcome, *, fallback: str) -> CursorClientError:
    """Map an upstream rejection to a credential-safe error.

    ``fallback`` is the fixed, operation-specific message and is always the
    carried message: upstream bodies are not trusted with message text,
    because a buggy or hostile endpoint could echo the credential that was
    sent. The upstream code passes through only when it matches a known
    protocol identifier; the HTTP status is preserved either way.
    """
    code = _extract_error_code(outcome.payload) if outcome.payload is not None else None
    return CursorClientError(code or f"http_{outcome.status}", fallback, outcome.status)


def _extract_error_code(payload: JsonObject) -> str | None:
    """Return the upstream error code when it is a known protocol identifier.

    Accepts the Connect-RPC envelope (``code``), the OAuth envelope (string
    ``error``), and the nested ``error: {code}`` shape. Anything that is not
    an allowlisted Connect or OAuth error code yields ``None`` so the caller
    degrades to ``http_<status>``.
    """
    for candidate in (payload.get("code"), payload.get("error")):
        if isinstance(candidate, Mapping):
            candidate = candidate.get("code")
        if isinstance(candidate, str):
            stripped = candidate.strip()
            if stripped in _KNOWN_ERROR_CODES:
                return stripped
    return None


def _response_too_large(status: int) -> CursorClientError:
    return CursorClientError(
        INVALID_RESPONSE_CODE,
        "Cursor response exceeded the response size limit",
        status,
    )
