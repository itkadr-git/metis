"""Isolated Antigravity auth/usage client.

This module owns the Antigravity building blocks the product needs before any
Antigravity integration work: the PKCE authorization-code flow against Google's
OAuth endpoints using the published Antigravity client identity, and the Cloud
Code usage probes (`loadCodeAssist`, the `onboardUser` long-running operation,
`fetchAvailableModels` and `retrieveUserQuotaSummary`) against the daily
cloudcode endpoint. It deliberately serves no model requests and touches no
account storage, routing state or quota persistence; request serving for the
Antigravity provider remains an unimplemented, separate change.

The endpoints, client identity and payload contracts encoded here are public
integration facts pinned from the published ``router-for-me/CLIProxyAPI``
sources (``internal/auth/antigravity/constants.go``, ``auth.go`` and
``cloudcode_probe.go``). No live Antigravity account was used to derive them,
and this client implements no inference and bypasses no Antigravity
restriction.

Credential safety: token values are never logged. Transport failures map to a
fixed, credential-free message (aiohttp and proxy exception text can embed
URLs and proxy credentials), upstream error text is never carried in a message
(a buggy or hostile endpoint could echo credential values), and only known
OAuth or Google RPC protocol identifiers pass through as the typed code. Two
lifecycle failures get dedicated exception types so callers can drive account
lifecycle without string matching: :class:`AntigravityInvalidGrantError` for a
rejected authorization code or refresh token, and
:class:`AntigravityTOSViolationError` for a Terms-of-Service violation reason
in a Google RPC error envelope.

Response safety: every response body read is bounded by
``ANTIGRAVITY_MAX_RESPONSE_BYTES``; an oversized body fails as an invalid
response instead of consuming unbounded memory.

Eligibility: the ``loadCodeAssist`` result carries a typed
:class:`AntigravityEligibilityVerdict` derived only from explicit upstream
evidence (a real quota project, a named paid/current/default tier, the
``projectValidationError``/``ineligibleTiers`` rejection markers pinned from
the upstream ``login_eligibility.go`` validator). The bare ``free-tier``
fallback in ``default_tier`` is a tier-resolution convenience and is never
treated as eligibility proof: a response with no explicit tier evidence is
``unknown``, not eligible. A verification demand from upstream surfaces as
``ineligible`` with the allowlisted ``VALIDATION_REQUIRED`` denial reason.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import math
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum, unique
from typing import Any, Final
from urllib.parse import quote, urlencode, urlparse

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
from app.core.types import JsonObject, JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.request_id import get_request_id
from app.core.utils.time import to_utc_naive

logger = logging.getLogger(__name__)

# Public Antigravity OAuth client identity and callback shape, pinned from the
# published router-for-me/CLIProxyAPI sources
# (internal/auth/antigravity/constants.go). The client id/secret pair is an
# installed application; like the Gemini CLI pair used by ``google_oauth.py``
# it is not treated as a secret upstream. The Antigravity pair is distinct from
# the Gemini CLI pair so the two providers cannot share credentials silently.
ANTIGRAVITY_OAUTH_CLIENT_ID: Final[str] = "1071006060591-tmhssin2h21lcre235vtolojh4g403ep.apps.googleusercontent.com"
ANTIGRAVITY_OAUTH_CLIENT_SECRET: Final[str] = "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"
ANTIGRAVITY_OAUTH_CALLBACK_PORT: Final[int] = 51121
ANTIGRAVITY_OAUTH_CALLBACK_PATH: Final[str] = "/oauth-callback"

# OAuth scopes required for Antigravity authentication (constants.go ``Scopes``).
ANTIGRAVITY_OAUTH_SCOPES: Final[tuple[str, ...]] = (
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/aicode",
    "https://www.googleapis.com/auth/cclog",
    "https://www.googleapis.com/auth/experimentsandconfigs",
)
ANTIGRAVITY_OAUTH_SCOPE: Final[str] = " ".join(ANTIGRAVITY_OAUTH_SCOPES)

# Google OAuth endpoints (constants.go).
ANTIGRAVITY_OAUTH_AUTHORIZATION_URL: Final[str] = "https://accounts.google.com/o/oauth2/v2/auth"
ANTIGRAVITY_OAUTH_TOKEN_URL: Final[str] = "https://oauth2.googleapis.com/token"

# Cloud Code API configuration (constants.go). The daily endpoint is the
# default base for every Cloud Code probe in this module.
ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL: Final[str] = "https://daily-cloudcode-pa.googleapis.com"
ANTIGRAVITY_CLOUDCODE_API_VERSION: Final[str] = "v1internal"
ANTIGRAVITY_LOAD_CODE_ASSIST_PATH: Final[str] = f"/{ANTIGRAVITY_CLOUDCODE_API_VERSION}:loadCodeAssist"
ANTIGRAVITY_ONBOARD_USER_PATH: Final[str] = f"/{ANTIGRAVITY_CLOUDCODE_API_VERSION}:onboardUser"
ANTIGRAVITY_AVAILABLE_MODELS_PATH: Final[str] = f"/{ANTIGRAVITY_CLOUDCODE_API_VERSION}:fetchAvailableModels"
ANTIGRAVITY_QUOTA_SUMMARY_PATH: Final[str] = f"/{ANTIGRAVITY_CLOUDCODE_API_VERSION}:retrieveUserQuotaSummary"

# Documented Cloud Code probe payload constants (auth.go, cloudcode_probe.go).
ANTIGRAVITY_LOAD_CODE_ASSIST_MODE: Final[str] = "FULL_ELIGIBILITY_CHECK"
ANTIGRAVITY_IDE_TYPE: Final[str] = "ANTIGRAVITY"
ANTIGRAVITY_DEFAULT_TIER: Final[str] = "free-tier"

# Workspace placeholders that are not upstream project IDs (auth.go
# ``IsLocalAntigravityProjectID``).
_LOCAL_ANTIGRAVITY_PROJECT_IDS: Final[frozenset[str]] = frozenset(
    {"outside-of-project", "default-cli-project", "agy-sobi-project"}
)

# Total timeout of one Antigravity HTTP exchange; fixed like the OAuth clients
# (PRINCIPLES.md P2). Callers may still pass ``timeout_seconds``.
ANTIGRAVITY_TIMEOUT_SECONDS: Final[float] = 30.0
# Token, catalog and quota payloads are small JSON documents; anything larger
# is rejected instead of read unbounded (mirrors the Cursor client).
ANTIGRAVITY_MAX_RESPONSE_BYTES: Final[int] = 1_048_576
# One shared deadline across the onboardUser POST and all LRO GET polls
# (auth.go ``onboardUserOperationTimeout``), plus the upstream polling bounds.
ANTIGRAVITY_ONBOARD_OPERATION_TIMEOUT_SECONDS: Final[float] = 30.0
ANTIGRAVITY_ONBOARD_POLL_INTERVAL_SECONDS: Final[float] = 1.0
ANTIGRAVITY_ONBOARD_MAX_POLL_ATTEMPTS: Final[int] = 30
_MAX_ONBOARD_OPERATION_NAME_LENGTH: Final[int] = 512

# Fixed credential-free transport error. aiohttp, SOCKS, and proxy exception
# messages can embed the target URL and proxy credentials, so the exception
# text is never echoed (mirrors the OAuth clients' transport boundary).
ANTIGRAVITY_TRANSPORT_ERROR_CODE: Final[str] = "transport_error"
ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE: Final[str] = (
    "Could not reach the Antigravity endpoints; check network/proxy egress"
)

INVALID_RESPONSE_CODE: Final[str] = "invalid_response"
INVALID_REQUEST_CODE: Final[str] = "invalid_request"
ONBOARD_TIMEOUT_CODE: Final[str] = "deadline_exceeded"

ANTIGRAVITY_INVALID_GRANT_MESSAGE: Final[str] = (
    "Antigravity authorization code or refresh token was rejected; reconnect the account"
)
ANTIGRAVITY_TOS_VIOLATION_CODE: Final[str] = "tos_violation"
ANTIGRAVITY_TOS_VIOLATION_MESSAGE: Final[str] = "Antigravity account is suspended for a Terms-of-Service violation"
ANTIGRAVITY_ONBOARD_TIMEOUT_MESSAGE: Final[str] = "Antigravity onboarding did not complete in time"

# Fixed credential-safe messages for known OAuth error codes. Server-provided
# ``error_description`` text is never echoed: it is server-controlled free text
# that could carry token fragments, so the code is matched against this
# allowlist and every message below is a repository constant. ``invalid_grant``
# is excluded here because it maps to the dedicated lifecycle error type.
_ANTIGRAVITY_OAUTH_ERROR_MESSAGES: Final[dict[str, str]] = {
    "access_denied": "Antigravity authorization was denied",
    "invalid_client": "Antigravity OAuth client id was rejected",
    "invalid_request": "Antigravity auth request was rejected",
    "invalid_scope": "Antigravity requested scopes were not granted",
    "unauthorized_client": "Antigravity client is not authorized for this grant",
    "unsupported_grant_type": "Antigravity auth request used an unsupported grant type",
}

# Fixed per-operation failure messages for the Cloud Code probes; upstream
# bodies never contribute message text.
_CLOUDCODE_ERROR_MESSAGES: Final[dict[str, str]] = {
    "loadCodeAssist": "Antigravity loadCodeAssist request failed",
    "onboarding": "Antigravity onboarding request failed",
    "onboarding poll": "Antigravity onboarding poll failed",
    "available models": "Antigravity available-models request failed",
    "quota summary": "Antigravity quota summary request failed",
}

# Terminal Antigravity Terms-of-Service violation reasons (auth.go
# ``IsTOSViolationReason``): they surface as the dedicated lifecycle error so
# callers can disable the account instead of retrying.
_TOS_VIOLATION_REASONS: Final[frozenset[str]] = frozenset(
    {"TOS_VIOLATION", "TOS_VIOLATION_CONTACT_SUPPORT", "WORKSPACE_TOS_VIOLATION_CONTACT_SUPPORT"}
)


class AntigravityClientError(Exception):
    """Credential-safe failure of one Antigravity auth/usage exchange.

    ``message`` is a fixed, operation-specific client-side string; upstream
    text is never carried, so it cannot echo credential values. ``code`` is the
    upstream error code only when it matches a known OAuth or Google RPC
    protocol identifier, else ``http_<status>``. ``status_code`` preserves the
    HTTP status when a response was received.
    """

    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class AntigravityInvalidGrantError(AntigravityClientError):
    """The authorization code or refresh token was rejected upstream.

    Lifecycle signal: the stored grant is unusable and the account must be
    reconnected; retrying the same grant cannot succeed.
    """


class AntigravityTOSViolationError(AntigravityClientError):
    """Upstream reported a terminal Antigravity Terms-of-Service violation.

    Lifecycle signal carried by a Google RPC ``ErrorInfo`` reason (in-band on a
    2xx response or attached to an HTTP failure). The account must be disabled
    rather than retried.
    """


@unique
class AntigravityEligibilityVerdict(str, Enum):
    """What the ``loadCodeAssist`` response proves about one account.

    The verdict is fail-closed and credential-free: only
    :attr:`AntigravityLoadCodeAssistResult.CONFIRMED` counts as proof that the
    account is eligible with a usable upstream project and an explicitly named
    tier.

    - ``CONFIRMED``: explicit tier evidence (a well-formed ``paidTier``/``currentTier``
      id or a default ``allowedTiers`` entry) plus a normalized quota project.
    - ``MISSING_PROJECT``: explicit tier evidence but no usable project ID.
    - ``INELIGIBLE``: upstream rejection evidence -- a ``projectValidationError``
      marker or an ``ineligibleTiers`` entry that rejects this account's tier
      (or cannot be confidently ignored). ``denial_reason`` carries the
      upstream reason code only when it matches the known denial-reason
      allowlist; a verification demand arrives as ``VALIDATION_REQUIRED``.
    - ``UNKNOWN``: incomplete response -- no explicit tier evidence at all.
      The ``free-tier`` fallback in ``default_tier`` does not count.
    """

    CONFIRMED = "confirmed"
    MISSING_PROJECT = "missing_project"
    INELIGIBLE = "ineligible"
    UNKNOWN = "unknown"


# Upstream tier-denial reason codes understood by the published
# ``login_eligibility.go`` validator. Only these protocol identifiers pass
# through as a typed denial reason; upstream text is never echoed.
_ANTIGRAVITY_TIER_DENIAL_REASONS: Final[frozenset[str]] = frozenset(
    {
        "DASHER_USER",
        "INELIGIBLE_ACCOUNT",
        "NON_USER_ACCOUNT",
        "RESTRICTED_AGE",
        "RESTRICTED_NETWORK",
        "UNKNOWN_LOCATION",
        "UNSUPPORTED_CLIENT",
        "UNSUPPORTED_LOCATION",
        "VALIDATION_REQUIRED",
    }
)


@dataclass(frozen=True, slots=True)
class AntigravityTokens:
    access_token: str
    refresh_token: str | None
    # Naive UTC (repo convention); ``None`` when the server omits ``expires_in``.
    expires_at: datetime | None
    scope: str | None


@dataclass(frozen=True, slots=True)
class AntigravityLoadCodeAssistResult:
    """Project and eligibility metadata from ``loadCodeAssist``.

    ``project_id`` is the normalized ``cloudaicompanionProject`` (local
    workspace placeholders are dropped), ``default_tier`` mirrors the upstream
    tier resolution (default allowed tier, else current tier, else
    ``free-tier``). ``eligibility`` is the typed verdict over the same
    response; unlike ``default_tier`` it never accepts the ``free-tier``
    fallback as evidence. ``denial_reason`` carries an upstream denial reason
    code only when it is on the known allowlist, else ``None``.
    ``eligibility_tier_id`` is the explicitly named tier the verdict used --
    the ``loginTierID`` resolution order ``paidTier`` -> ``currentTier`` ->
    default ``allowedTiers`` entry, and ``None`` when the response named no
    tier at all. It is the tier an ``onboardUser`` call may request, because
    it exists exactly when the verdict carries explicit tier evidence.
    """

    project_id: str | None
    current_tier: str | None
    paid_tier: str | None
    default_tier: str
    eligibility: AntigravityEligibilityVerdict
    denial_reason: str | None = None
    eligibility_tier_id: str | None = None


@dataclass(frozen=True, slots=True)
class AntigravityAvailableModels:
    """Per-account model catalog from ``fetchAvailableModels``."""

    model_ids: tuple[str, ...]
    web_search_model_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AntigravityQuotaBucket:
    """One per-model quota bucket from ``retrieveUserQuotaSummary``."""

    model_id: str | None
    display_name: str | None
    remaining_fraction: float | None
    reset_time: str | None
    quota_type: str | None


@dataclass(frozen=True, slots=True)
class AntigravityQuotaMetric:
    """One named metric from the quota summary block."""

    key: str
    label: str
    value: float
    unit: str | None


@dataclass(frozen=True, slots=True)
class AntigravityQuotaSummary:
    buckets: tuple[AntigravityQuotaBucket, ...]
    metrics: tuple[AntigravityQuotaMetric, ...]


@dataclass(frozen=True, slots=True)
class _UpstreamOutcome:
    """Bounded read of one Antigravity HTTP exchange."""

    status: int
    payload: JsonObject | None
    truncated: bool


class _AntigravityTokenPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    access_token: StrictStr | None = None
    refresh_token: StrictStr | None = None
    token_type: StrictStr | None = None
    scope: StrictStr | None = None
    expires_in: int | None = None
    error: StrictStr | None = None
    error_description: StrictStr | None = None


# -- public pure helpers ------------------------------------------------------


def pkce_challenge(verifier: str) -> str:
    """Return the PKCE ``S256`` challenge for a code verifier."""
    digest = hashlib.sha256(verifier.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def generate_pkce_pair() -> tuple[str, str]:
    """Return a ``(code_verifier, code_challenge)`` PKCE S256 pair.

    The verifier is 96 random bytes base64url-encoded without padding, matching
    the upstream ``GeneratePKCECodes`` shape.
    """
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(96)).rstrip(b"=").decode("ascii")
    return verifier, pkce_challenge(verifier)


def generate_state() -> str:
    """Return a random 32-byte hex state value."""
    return secrets.token_hex(32)


def callback_redirect_uri(port: int = ANTIGRAVITY_OAUTH_CALLBACK_PORT) -> str:
    """Return the loopback redirect URI the Antigravity callback flow binds."""
    if not 1 <= port <= 65535:
        raise ValueError("callback port must be within 1..65535")
    return f"http://localhost:{port}{ANTIGRAVITY_OAUTH_CALLBACK_PATH}"


def is_local_project_id(raw: str) -> bool:
    """Identify workspace placeholders that are not upstream project IDs."""
    value = raw.strip().lower()
    if value.startswith("projects/"):
        value = value[len("projects/") :]
    return value in _LOCAL_ANTIGRAVITY_PROJECT_IDS


def normalize_quota_project_id(raw: str) -> str:
    """Extract the bare Google Cloud project ID, dropping local placeholders.

    Mirrors the upstream ``NormalizeQuotaProjectID``: at most one leading
    case-insensitive ``projects/`` prefix is stripped, and empty values,
    whitespace, control characters, path separators and local workspace
    placeholders normalize to an empty string.
    """
    if any(ord(char) < 32 or ord(char) == 127 for char in raw):
        return ""
    trimmed = raw.strip()
    if trimmed == "":
        return ""
    prefix = "projects/"
    if trimmed.lower().startswith(prefix):
        trimmed = trimmed[len(prefix) :]
    if trimmed == "" or is_local_project_id(trimmed):
        return ""
    if any(char == "/" or char.isspace() or ord(char) < 32 or ord(char) == 127 for char in trimmed):
        return ""
    return trimmed


def build_authorization_url(
    *,
    state: str,
    code_challenge: str,
    redirect_uri: str | None = None,
    scope: str | None = None,
    client_id: str | None = None,
) -> str:
    """Build the Antigravity authorization URL with PKCE S256 and offline access.

    Mirrors the upstream ``BuildAuthURLWithPKCE`` parameter set: offline
    access, consent prompt, the six-scope set and the loopback callback
    redirect (``http://localhost:51121/oauth-callback``) unless overridden. The
    ``state`` and ``code_challenge`` come from :func:`generate_state` and
    :func:`generate_pkce_pair`; both are required because this client always
    authorizes with PKCE.
    """
    if not state.strip():
        raise ValueError("authorization URL requires a state value")
    if not code_challenge.strip():
        raise ValueError("authorization URL requires a PKCE code challenge")
    params = {
        "access_type": "offline",
        "client_id": client_id or ANTIGRAVITY_OAUTH_CLIENT_ID,
        "prompt": "consent",
        "redirect_uri": redirect_uri or callback_redirect_uri(),
        "response_type": "code",
        "scope": scope or ANTIGRAVITY_OAUTH_SCOPE,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    query = urlencode(params, quote_via=quote)
    return f"{ANTIGRAVITY_OAUTH_AUTHORIZATION_URL}?{query}"


# -- OAuth token endpoints ----------------------------------------------------


async def exchange_authorization_code(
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
) -> AntigravityTokens:
    """Swap an Antigravity authorization code (plus PKCE verifier) for tokens."""
    if not code:
        raise AntigravityClientError(
            INVALID_REQUEST_CODE, "Antigravity authorization exchange requires an authorization code"
        )
    if not code_verifier:
        raise AntigravityClientError(
            INVALID_REQUEST_CODE, "Antigravity authorization exchange requires a PKCE code verifier"
        )
    status, data = await _send_token_form(
        ANTIGRAVITY_OAUTH_TOKEN_URL,
        payload={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": ANTIGRAVITY_OAUTH_CLIENT_ID,
            "client_secret": ANTIGRAVITY_OAUTH_CLIENT_SECRET,
            "redirect_uri": redirect_uri or callback_redirect_uri(),
            "code_verifier": code_verifier,
        },
        operation="authorization exchange",
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
    )
    return _token_result(data, status_code=status, now=now)


async def refresh_tokens(
    *,
    refresh_token: str,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
    now: datetime | None = None,
) -> AntigravityTokens:
    """Exchange an Antigravity refresh token for fresh tokens.

    When the response omits ``refresh_token`` the previous refresh token stays
    valid, so it is carried over instead of being dropped.
    """
    if not refresh_token:
        raise AntigravityClientError(INVALID_REQUEST_CODE, "Antigravity refresh requires a refresh token")
    status, data = await _send_token_form(
        ANTIGRAVITY_OAUTH_TOKEN_URL,
        payload={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": ANTIGRAVITY_OAUTH_CLIENT_ID,
            "client_secret": ANTIGRAVITY_OAUTH_CLIENT_SECRET,
        },
        operation="token refresh",
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
    )
    tokens = _token_result(data, status_code=status, now=now)
    if tokens.refresh_token is None:
        return AntigravityTokens(
            access_token=tokens.access_token,
            refresh_token=refresh_token,
            expires_at=tokens.expires_at,
            scope=tokens.scope,
        )
    return tokens


# -- Cloud Code probes --------------------------------------------------------


async def load_code_assist(
    access_token: str,
    *,
    project: str | None = None,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> AntigravityLoadCodeAssistResult:
    """Read project and eligibility metadata from daily ``loadCodeAssist``.

    POSTs the documented full-eligibility-check body
    (``metadata.ideType=ANTIGRAVITY``, ``mode=FULL_ELIGIBILITY_CHECK``) with an
    optional normalized ``cloudaicompanionProject``. A response whose payload
    is missing or malformed fails as an invalid response; an in-band Google RPC
    error envelope fails like an HTTP error.
    """
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="Antigravity loadCodeAssist",
    )
    _require_access_token(access_token, "Antigravity loadCodeAssist requires an access token")
    body: dict[str, JsonValue] = {
        "metadata": {"ideType": ANTIGRAVITY_IDE_TYPE},
        "mode": ANTIGRAVITY_LOAD_CODE_ASSIST_MODE,
    }
    normalized_project = normalize_quota_project_id(project or "")
    if normalized_project:
        body["cloudaicompanionProject"] = normalized_project
    payload = await _cloudcode_request(
        "POST",
        _cloudcode_url(ANTIGRAVITY_LOAD_CODE_ASSIST_PATH, base_url),
        operation="loadCodeAssist",
        access_token=access_token,
        json_body=body,
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
    )
    current_tier = _tier_id(payload, "currentTier", "current_tier")
    project_id = _extract_project_id(payload) or None
    eligibility, denial_reason = _eligibility_verdict(payload, project_id)
    return AntigravityLoadCodeAssistResult(
        project_id=project_id,
        current_tier=current_tier,
        paid_tier=_tier_id(payload, "paidTier", "paid_tier"),
        default_tier=_default_tier_id(payload, current_tier),
        eligibility=eligibility,
        denial_reason=denial_reason,
        eligibility_tier_id=_explicit_eligibility_tier(payload),
    )


async def onboard_user(
    access_token: str,
    *,
    tier_id: str,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float | None = None,
    max_poll_attempts: int | None = None,
    operation_timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> str:
    """Run the ``onboardUser`` long-running operation and return the project ID.

    POSTs ``/v1internal:onboardUser`` exactly once with the requested tier, then
    polls ``GET /v1internal/<operation name>`` until ``done`` with a project ID
    in the response. The poll URL is rebuilt from the upstream operation name
    under strict character and host checks so a hostile name cannot redirect the
    poll. One shared deadline covers the POST and every poll; exhausting the
    deadline or the poll-attempt cap fails as ``deadline_exceeded`` and never
    fires a duplicate POST, because an ambiguous onboarding may already be in
    flight upstream.
    """
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="Antigravity onboarding",
    )
    _require_access_token(access_token, "Antigravity onboarding requires an access token")
    if not tier_id:
        raise AntigravityClientError(INVALID_REQUEST_CODE, "Antigravity onboarding requires a tier id")
    endpoint_base = (base_url or ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL).rstrip("/")
    timeout = timeout_seconds or ANTIGRAVITY_TIMEOUT_SECONDS
    poll_interval = (
        poll_interval_seconds if poll_interval_seconds is not None else ANTIGRAVITY_ONBOARD_POLL_INTERVAL_SECONDS
    )
    max_attempts = max_poll_attempts if max_poll_attempts is not None else ANTIGRAVITY_ONBOARD_MAX_POLL_ATTEMPTS
    operation_timeout = (
        operation_timeout_seconds
        if operation_timeout_seconds is not None
        else ANTIGRAVITY_ONBOARD_OPERATION_TIMEOUT_SECONDS
    )
    deadline = asyncio.get_running_loop().time() + operation_timeout
    payload = await _cloudcode_request(
        "POST",
        f"{endpoint_base}{ANTIGRAVITY_ONBOARD_USER_PATH}",
        operation="onboarding",
        access_token=access_token,
        json_body={"tierId": tier_id, "metadata": {"ideType": ANTIGRAVITY_IDE_TYPE}},
        timeout_seconds=timeout,
        session=session,
        route=route,
        codex_client=codex_client,
    )
    project = _completed_onboard_project(payload)
    if project is not None:
        return project
    raw_name = payload.get("name")
    poll_url = _onboard_poll_url(endpoint_base, raw_name if isinstance(raw_name, str) else "")
    for _attempt in range(max_attempts):
        if asyncio.get_running_loop().time() >= deadline:
            raise AntigravityClientError(ONBOARD_TIMEOUT_CODE, ANTIGRAVITY_ONBOARD_TIMEOUT_MESSAGE)
        if poll_interval > 0:
            await asyncio.sleep(poll_interval)
        poll_payload = await _cloudcode_request(
            "GET",
            poll_url,
            operation="onboarding poll",
            access_token=access_token,
            json_body=None,
            timeout_seconds=timeout,
            session=session,
            route=route,
            codex_client=codex_client,
        )
        project = _completed_onboard_project(poll_payload)
        if project is not None:
            return project
    raise AntigravityClientError(ONBOARD_TIMEOUT_CODE, ANTIGRAVITY_ONBOARD_TIMEOUT_MESSAGE)


async def fetch_available_models(
    access_token: str,
    *,
    project: str | None = None,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> AntigravityAvailableModels:
    """Fetch the per-account model catalog from daily ``fetchAvailableModels``.

    Returns the catalog model IDs and the web-search model IDs. A non-object
    ``models`` block or a non-list ``webSearchModelIds`` block fails as an
    invalid response; deep per-model capability hints stay with the later
    integration change.
    """
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="Antigravity available-models fetch",
    )
    _require_access_token(access_token, "Antigravity available-models fetch requires an access token")
    body: dict[str, JsonValue] = {}
    normalized_project = normalize_quota_project_id(project or "")
    if normalized_project:
        body["project"] = normalized_project
    payload = await _cloudcode_request(
        "POST",
        _cloudcode_url(ANTIGRAVITY_AVAILABLE_MODELS_PATH, base_url),
        operation="available models",
        access_token=access_token,
        json_body=body,
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
    )
    models_block = payload.get("models")
    if models_block is not None and not isinstance(models_block, Mapping):
        logger.warning("Antigravity models payload invalid request_id=%s", get_request_id())
        raise AntigravityClientError(INVALID_RESPONSE_CODE, "Antigravity available-models response invalid")
    raw_keys = [str(key).strip() for key in (models_block.keys() if models_block else [])]
    model_ids = tuple(sorted({key for key in raw_keys if key}))
    web_search_block = payload.get("webSearchModelIds")
    web_search_ids: tuple[str, ...] = ()
    if web_search_block is not None:
        if not isinstance(web_search_block, list):
            logger.warning("Antigravity models payload invalid request_id=%s", get_request_id())
            raise AntigravityClientError(INVALID_RESPONSE_CODE, "Antigravity available-models response invalid")
        web_search_ids = tuple(item.strip() for item in web_search_block if isinstance(item, str) and item.strip())
    return AntigravityAvailableModels(model_ids=model_ids, web_search_model_ids=web_search_ids)


async def fetch_quota_summary(
    access_token: str,
    *,
    project: str,
    base_url: str | None = None,
    timeout_seconds: float | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> AntigravityQuotaSummary:
    """Fetch the quota summary from daily ``retrieveUserQuotaSummary``.

    The upstream operation requires a project, so an empty one fails before any
    network I/O. Buckets are read from ``groups[].buckets[]`` (snake_case and
    camelCase variants) and named metrics from the ``summary`` block; a response
    carrying neither fails as an invalid response.
    """
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation="Antigravity quota summary fetch",
    )
    _require_access_token(access_token, "Antigravity quota summary fetch requires an access token")
    trimmed_project = project.strip()
    if not trimmed_project:
        raise AntigravityClientError(INVALID_REQUEST_CODE, "Antigravity quota summary fetch requires a project")
    payload = await _cloudcode_request(
        "POST",
        _cloudcode_url(ANTIGRAVITY_QUOTA_SUMMARY_PATH, base_url),
        operation="quota summary",
        access_token=access_token,
        json_body={"project": trimmed_project},
        timeout_seconds=timeout_seconds,
        session=session,
        route=route,
        codex_client=codex_client,
    )
    buckets = _parse_quota_buckets(payload)
    metrics = _parse_quota_metrics(payload)
    if not buckets and not metrics:
        logger.warning("Antigravity quota payload missing quota data request_id=%s", get_request_id())
        raise AntigravityClientError(INVALID_RESPONSE_CODE, "Antigravity quota summary response missing quota data")
    return AntigravityQuotaSummary(buckets=buckets, metrics=metrics)


# -- internal: OAuth form exchange -------------------------------------------


async def _send_token_form(
    url: str,
    *,
    payload: dict[str, str],
    operation: str,
    timeout_seconds: float | None,
    session: aiohttp.ClientSession | None,
    route: ResolvedUpstreamRoute | None,
    codex_client: CodexClient | None,
    allow_direct_egress: bool,
) -> tuple[int, JsonObject]:
    """POST one form-encoded OAuth grant over the route or direct egress."""
    require_route_or_direct_egress_opt_in(
        route=route,
        allow_direct_egress=allow_direct_egress,
        operation=f"Antigravity {operation}",
    )
    encoded = urlencode(payload, quote_via=quote)
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    request_id = get_request_id()
    if request_id:
        headers["x-request-id"] = request_id
    if route is not None:
        resp = await _send_via_route(
            "POST",
            url,
            route=route,
            codex_client=codex_client,
            data=encoded,
            headers=headers,
            timeout=timeout_seconds or ANTIGRAVITY_TIMEOUT_SECONDS,
        )
        outcome = await _read_outcome(resp)
    else:
        timeout = aiohttp.ClientTimeout(total=timeout_seconds or ANTIGRAVITY_TIMEOUT_SECONDS)
        try:
            async with lease_http_session(session) as client_session:
                async with client_session.post(url, data=encoded, headers=headers, timeout=timeout) as resp:
                    outcome = await _read_outcome(resp)
        except (
            aiohttp.ClientError,
            asyncio.TimeoutError,
            ProxyConnectionError,
            ProxyError,
            ProxyTimeoutError,
        ) as exc:
            _log_transport_failure(operation, exc)
            raise AntigravityClientError(
                ANTIGRAVITY_TRANSPORT_ERROR_CODE, ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE
            ) from None
    if outcome.truncated:
        raise _response_too_large(outcome.status)
    return outcome.status, outcome.payload if outcome.payload is not None else {}


def _token_result(data: JsonObject, *, status_code: int, now: datetime | None) -> AntigravityTokens:
    if status_code >= 400:
        # Google error bodies vary (flat OAuth codes, nested error objects,
        # HTML from fronting proxies): reduce whatever is there to the
        # allowlisted code or the status-derived code with a fixed message.
        code = _extract_oauth_error_code(data) if isinstance(data, Mapping) else None
        raise _oauth_error_from_code(code or "", status_code=status_code)
    if not isinstance(data, Mapping):
        logger.warning("Antigravity token response invalid request_id=%s", get_request_id())
        raise AntigravityClientError(INVALID_RESPONSE_CODE, "Antigravity auth response invalid")
    try:
        payload = _AntigravityTokenPayload.model_validate(dict(data))
    except ValidationError:
        logger.warning("Antigravity token response invalid request_id=%s", get_request_id())
        raise AntigravityClientError(INVALID_RESPONSE_CODE, "Antigravity auth response invalid") from None
    if payload.error is not None:
        raise _oauth_error_from_code(payload.error, status_code=status_code)
    if payload.access_token is None:
        logger.warning("Antigravity token response missing tokens request_id=%s", get_request_id())
        raise AntigravityClientError(INVALID_RESPONSE_CODE, "Antigravity auth response missing tokens")
    expires_in = payload.expires_in
    expires_at = None
    if expires_in is not None and expires_in > 0:
        moment = now if now is not None else datetime.now(timezone.utc)
        expires_at = to_utc_naive(moment) + timedelta(seconds=expires_in)
    return AntigravityTokens(
        access_token=payload.access_token,
        refresh_token=payload.refresh_token,
        expires_at=expires_at,
        scope=payload.scope,
    )


def _extract_oauth_error_code(data: JsonObject) -> str | None:
    raw_error = data.get("error")
    if isinstance(raw_error, str) and raw_error:
        return raw_error
    if isinstance(raw_error, Mapping):
        nested = raw_error.get("code") or raw_error.get("error")
        if isinstance(nested, str) and nested:
            return nested
    return None


def _oauth_error_from_code(code: str, *, status_code: int | None) -> AntigravityClientError:
    if code == "invalid_grant":
        return AntigravityInvalidGrantError("invalid_grant", ANTIGRAVITY_INVALID_GRANT_MESSAGE, status_code)
    resolved_code = code if code in _ANTIGRAVITY_OAUTH_ERROR_MESSAGES else _status_error_code(status_code)
    message = _ANTIGRAVITY_OAUTH_ERROR_MESSAGES.get(resolved_code, "Antigravity auth request failed")
    return AntigravityClientError(resolved_code, message, status_code)


def _status_error_code(status_code: int | None) -> str:
    return f"http_{status_code}" if status_code else INVALID_RESPONSE_CODE


# -- internal: Cloud Code transport ------------------------------------------


def _cloudcode_url(path: str, base_url: str | None) -> str:
    return f"{(base_url or ANTIGRAVITY_DAILY_CLOUDCODE_BASE_URL).rstrip('/')}{path}"


def _require_access_token(access_token: str, message: str) -> None:
    if not access_token:
        raise AntigravityClientError(INVALID_REQUEST_CODE, message)


async def _cloudcode_request(
    method: str,
    url: str,
    *,
    operation: str,
    access_token: str,
    json_body: dict[str, JsonValue] | None,
    timeout_seconds: float | None,
    session: aiohttp.ClientSession | None,
    route: ResolvedUpstreamRoute | None,
    codex_client: CodexClient | None,
) -> JsonObject:
    """Run one Cloud Code probe and return its parsed JSON object payload.

    HTTP failures and in-band Google RPC error envelopes map to credential-safe
    errors; a malformed success payload fails as an invalid response.
    """
    headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
    request_id = get_request_id()
    if request_id:
        headers["x-request-id"] = request_id
    if route is not None:
        resp = await _send_via_route(
            method,
            url,
            route=route,
            codex_client=codex_client,
            headers=headers,
            json_body=json_body,
            timeout=timeout_seconds or ANTIGRAVITY_TIMEOUT_SECONDS,
        )
        outcome = await _read_outcome(resp)
    else:
        outcome = await _cloudcode_request_direct(
            method,
            url,
            headers=headers,
            json_body=json_body,
            timeout_seconds=timeout_seconds or ANTIGRAVITY_TIMEOUT_SECONDS,
            session=session,
        )
    if outcome.truncated:
        raise _response_too_large(outcome.status)
    if outcome.status >= 400:
        raise _cloudcode_error(operation, status=outcome.status, payload=outcome.payload)
    payload = outcome.payload
    if payload is None or _has_in_band_rpc_error(payload):
        if payload is not None:
            raise _cloudcode_error(operation, status=outcome.status, payload=payload)
        logger.warning("Antigravity %s response invalid request_id=%s", operation, get_request_id())
        raise AntigravityClientError(INVALID_RESPONSE_CODE, "Antigravity cloudcode response invalid")
    return payload


async def _cloudcode_request_direct(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    json_body: dict[str, JsonValue] | None,
    timeout_seconds: float,
    session: aiohttp.ClientSession | None,
) -> _UpstreamOutcome:
    """Direct-egress Cloud Code request over the shared outbound session."""
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    request_kwargs: dict[str, Any] = {"headers": headers, "timeout": timeout}
    if json_body is not None:
        request_kwargs["json"] = json_body
    try:
        async with lease_http_session(session) as client_session:
            async with client_session.request(method, url, **request_kwargs) as resp:
                return await _read_outcome(resp)
    except (
        aiohttp.ClientError,
        asyncio.TimeoutError,
        ProxyConnectionError,
        ProxyError,
        ProxyTimeoutError,
    ) as exc:
        _log_transport_failure("cloudcode request", exc)
        raise AntigravityClientError(ANTIGRAVITY_TRANSPORT_ERROR_CODE, ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE) from None


async def _send_via_route(
    method: str,
    url: str,
    *,
    route: ResolvedUpstreamRoute,
    codex_client: CodexClient | None,
    headers: dict[str, str],
    timeout: float,
    data: str | None = None,
    json_body: dict[str, JsonValue] | None = None,
) -> Any:
    """Routed request through the resolved upstream proxy route.

    Reuses the shared route transport the OAuth clients use. A supplied
    ``codex_client`` stays owned by the caller; a constructed one is closed
    here.
    """
    kwargs: dict[str, Any] = {"headers": headers, "timeout": timeout}
    if data is not None:
        kwargs["data"] = data
    elif json_body is not None:
        kwargs["json"] = json_body
    owns_codex_client = codex_client is None
    active_codex_client = codex_client or CodexClient(create_codex_session())
    try:
        return await active_codex_client.request(method, url, route=route, **kwargs)
    except CodexTransportError as exc:
        _log_transport_failure("routed request", exc)
        raise AntigravityClientError(ANTIGRAVITY_TRANSPORT_ERROR_CODE, ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE) from None
    finally:
        if owns_codex_client:
            await active_codex_client.close()


def _log_transport_failure(operation: str, exc: BaseException) -> None:
    logger.warning(
        "Antigravity %s transport failure request_id=%s exception_type=%s",
        operation,
        get_request_id(),
        type(exc).__name__,
    )


# -- internal: eligibility verdict --------------------------------------------


def _well_formed_metadata_id(value: str) -> bool:
    """Mirror the upstream metadata-id shape ``^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$``."""

    if not 1 <= len(value) <= 64:
        return False
    first = value[0]
    if not (first.isascii() and first.isalnum()):
        return False
    return all(char.isascii() and (char.isalnum() or char in "-_") for char in value[1:])


def _explicit_eligibility_tier(payload: JsonObject) -> str | None:
    """The explicitly named tier the response offers this account.

    Mirrors the upstream ``loginTierID`` resolution order -- ``paidTier`` id,
    then ``currentTier`` id, then a default ``allowedTiers`` entry -- without
    the ``free-tier`` fallback: ``None`` means the response named no tier at
    all, which is never eligibility proof.
    """

    for keys in (("paidTier", "paid_tier"), ("currentTier", "current_tier")):
        for key in keys:
            tier = payload.get(key)
            if isinstance(tier, Mapping):
                tier_id = tier.get("id")
                if isinstance(tier_id, str) and _well_formed_metadata_id(tier_id.strip()):
                    return tier_id.strip()
    for key in ("allowedTiers", "allowed_tiers"):
        tiers = payload.get(key)
        if not isinstance(tiers, list):
            continue
        for tier in tiers:
            if not isinstance(tier, Mapping):
                continue
            if tier.get("isDefault") is not True and tier.get("is_default") is not True:
                continue
            tier_id = tier.get("id")
            if isinstance(tier_id, str) and _well_formed_metadata_id(tier_id.strip()):
                return tier_id.strip()
    return None


def _single_known_denial_reason(tier: Mapping[str, JsonValue] | None) -> str | None:
    """The entry's denial reason when it is exactly one allowlisted code."""

    if tier is None:
        return None
    reason: str | None = None
    for field in ("reasonCode", "reason_code"):
        if field in tier:
            code = tier[field]
            if not isinstance(code, str) or code not in _ANTIGRAVITY_TIER_DENIAL_REASONS:
                return None
            if reason is not None and code != reason:
                return None
            reason = code
    return reason


def _ineligible_tier_rejection(payload: JsonObject) -> str | None:
    """Read the ``ineligibleTiers`` block as a rejection of this account.

    Mirrors the upstream ``validateLoginEligibility`` loop: a well-formed
    rejection of *another* tier carrying exactly one known reason code can be
    ignored; everything else -- a malformed list, a malformed or unusable tier
    id, a rejection of this account's tier (or a block present with no
    resolvable tier to compare against), or a reason block that is missing,
    unknown or conflicting -- is a rejection. Returns the allowlisted denial
    reason when the rejecting entry names exactly one, ``""`` for a rejection
    without a usable reason, and ``None`` when the block is absent or fully
    ignorable.
    """

    block: JsonValue | None = None
    present = False
    for key in ("ineligibleTiers", "ineligible_tiers"):
        if key in payload:
            block = payload[key]
            present = True
            break
    if not present:
        return None
    if not isinstance(block, list):
        return ""
    target = _explicit_eligibility_tier(payload)
    for raw in block:
        tier = raw if isinstance(raw, Mapping) else None
        entry_id = ""
        if tier is not None:
            for field in ("tierId", "tier_id"):
                if field in tier:
                    value = tier[field]
                    if not isinstance(value, str) or not _well_formed_metadata_id(value):
                        return ""
                    if entry_id != "" and value != entry_id:
                        return ""
                    entry_id = value
        if target is None or entry_id == "" or entry_id.lower() == target.lower():
            return _single_known_denial_reason(tier) or ""
        # An understood rejection of another tier alone can be ignored.
        if tier is not None and _single_known_denial_reason(tier) is None:
            return ""
    return None


def _eligibility_verdict(
    payload: JsonObject, project_id: str | None
) -> tuple[AntigravityEligibilityVerdict, str | None]:
    """Reduce a ``loadCodeAssist`` payload to the typed verdict and reason.

    Rejection markers win first (upstream validates them before any tier
    resolution), then the explicit-tier demand, then the project demand.
    """

    for key in ("projectValidationError", "project_validation_error"):
        if payload.get(key) is not None:
            return (AntigravityEligibilityVerdict.INELIGIBLE, None)
    rejection = _ineligible_tier_rejection(payload)
    if rejection is not None:
        return (AntigravityEligibilityVerdict.INELIGIBLE, rejection or None)
    if _explicit_eligibility_tier(payload) is None:
        return (AntigravityEligibilityVerdict.UNKNOWN, None)
    if not project_id:
        return (AntigravityEligibilityVerdict.MISSING_PROJECT, None)
    return (AntigravityEligibilityVerdict.CONFIRMED, None)


# -- internal: Cloud Code payload parsing ------------------------------------


def _completed_onboard_project(payload: JsonObject) -> str | None:
    """Return the project ID when the operation is done, else ``None``.

    A done operation without a usable project ID is an invalid response, not a
    reason to keep polling or to re-POST.
    """
    if payload.get("done") is not True:
        return None
    response_block = payload.get("response")
    project = _extract_project_id(response_block) if isinstance(response_block, Mapping) else ""
    if not project:
        logger.warning("Antigravity onboarding response missing project request_id=%s", get_request_id())
        raise AntigravityClientError(INVALID_RESPONSE_CODE, "Antigravity onboarding response missing project")
    return project


def _onboard_poll_url(base_url: str, raw_name: str) -> str:
    """Build the LRO poll URL from the upstream operation name.

    Mirrors the upstream validation: bounded length, no URL scheme, no query,
    fragment, whitespace or control characters, no path traversal segments, and
    the result must stay on the onboarding base host so a hostile name cannot
    redirect the poll.
    """
    name = raw_name.strip()
    invalid = AntigravityClientError(INVALID_RESPONSE_CODE, "Antigravity onboarding returned an invalid operation name")
    if not name or len(name) > _MAX_ONBOARD_OPERATION_NAME_LENGTH:
        raise invalid
    if "://" in name or any(char in name for char in "?#@%\\"):
        raise invalid
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in name):
        raise invalid
    name = name.lstrip("/")
    api_prefix = f"{ANTIGRAVITY_CLOUDCODE_API_VERSION}/"
    if name.startswith(api_prefix):
        name = name[len(api_prefix) :]
    if not name or name == ANTIGRAVITY_CLOUDCODE_API_VERSION or name.startswith(api_prefix):
        raise invalid
    for segment in name.split("/"):
        if segment in ("", ".", ".."):
            raise invalid
        if not all(char.isalnum() or char in "-_.:~" for char in segment):
            raise invalid
    parsed_base = urlparse(base_url)
    if parsed_base.scheme not in ("http", "https") or not parsed_base.netloc:
        raise invalid
    poll_url = f"{base_url.rstrip('/')}/{ANTIGRAVITY_CLOUDCODE_API_VERSION}/{name}"
    parsed_poll = urlparse(poll_url)
    if parsed_poll.scheme != parsed_base.scheme or parsed_poll.netloc != parsed_base.netloc:
        raise invalid
    return poll_url


def _extract_project_id(payload: JsonValue) -> str:
    """Extract the normalized quota project from a cloudcode payload."""
    if not isinstance(payload, Mapping):
        return ""
    for key in ("cloudaicompanionProject", "cloudaicompanion_project", "projectId", "project"):
        value = payload.get(key)
        if isinstance(value, str):
            project = normalize_quota_project_id(value)
            if project:
                return project
        elif isinstance(value, Mapping):
            nested = value.get("id")
            if isinstance(nested, str):
                project = normalize_quota_project_id(nested)
                if project:
                    return project
    return ""


def _tier_id(payload: JsonObject, *keys: str) -> str | None:
    for key in keys:
        tier = payload.get(key)
        if isinstance(tier, Mapping):
            tier_id = tier.get("id")
            if isinstance(tier_id, str) and tier_id.strip():
                return tier_id.strip()
    return None


def _default_tier_id(payload: JsonObject, current_tier: str | None) -> str:
    allowed_tiers = payload.get("allowedTiers")
    if isinstance(allowed_tiers, list):
        for tier in allowed_tiers:
            if isinstance(tier, Mapping) and tier.get("isDefault") is True:
                tier_id = tier.get("id")
                if isinstance(tier_id, str) and tier_id.strip():
                    return tier_id.strip()
    if current_tier:
        return current_tier
    return ANTIGRAVITY_DEFAULT_TIER


def _has_in_band_rpc_error(payload: JsonObject) -> bool:
    error = payload.get("error")
    if not isinstance(error, Mapping):
        return False
    return any(error.get(key) for key in ("code", "status", "message", "details"))


def _rpc_error_reasons(payload: JsonObject) -> tuple[str, ...]:
    """Return the google.rpc ``ErrorInfo`` reasons of an in-band error."""
    error = payload.get("error")
    if not isinstance(error, Mapping):
        return ()
    details = error.get("details")
    if not isinstance(details, list):
        return ()
    reasons = []
    for detail in details:
        if isinstance(detail, Mapping):
            reason = detail.get("reason")
            if isinstance(reason, str) and reason.strip():
                reasons.append(reason.strip().upper())
    return tuple(reasons)


def _rpc_status_code(payload: JsonObject) -> str | None:
    """Return the RPC ``status`` identifier of an in-band error, if any."""
    error = payload.get("error")
    if isinstance(error, Mapping):
        status = error.get("status")
        if isinstance(status, str) and status.strip():
            return status.strip()
    return None


def _cloudcode_error(operation: str, *, status: int, payload: JsonObject | None) -> AntigravityClientError:
    """Map a Cloud Code failure to a credential-safe error.

    The carried message is always the fixed per-operation constant: upstream
    bodies are not trusted with message text, because a buggy or hostile
    endpoint could echo the access token that was sent. A Terms-of-Service
    violation reason becomes the dedicated lifecycle error; otherwise the RPC
    status identifier (a protocol enum, not free text) or the HTTP status
    becomes the typed code.
    """
    if payload is not None:
        if any(reason in _TOS_VIOLATION_REASONS for reason in _rpc_error_reasons(payload)):
            return AntigravityTOSViolationError(
                ANTIGRAVITY_TOS_VIOLATION_CODE, ANTIGRAVITY_TOS_VIOLATION_MESSAGE, status
            )
        rpc_status = _rpc_status_code(payload)
        if rpc_status is not None:
            return AntigravityClientError(rpc_status, _CLOUDCODE_ERROR_MESSAGES[operation], status)
    return AntigravityClientError(f"http_{status}", _CLOUDCODE_ERROR_MESSAGES[operation], status)


def _parse_quota_buckets(payload: JsonObject) -> tuple[AntigravityQuotaBucket, ...]:
    groups = payload.get("groups")
    if not isinstance(groups, list):
        return ()
    buckets: list[AntigravityQuotaBucket] = []
    for group in groups:
        if not isinstance(group, Mapping):
            continue
        group_buckets = group.get("buckets")
        if not isinstance(group_buckets, list):
            continue
        for bucket in group_buckets:
            if isinstance(bucket, Mapping):
                parsed = _parse_quota_bucket(bucket)
                if parsed is not None:
                    buckets.append(parsed)
    return tuple(buckets)


def _parse_quota_bucket(bucket: Mapping[str, JsonValue]) -> AntigravityQuotaBucket | None:
    model_block = bucket.get("model")
    model_id = _string_or_none(bucket.get("modelId"))
    display_name = _string_or_none(bucket.get("displayName"))
    if isinstance(model_block, Mapping):
        model_id = _string_or_none(model_block.get("modelId")) or model_id
        display_name = _string_or_none(model_block.get("displayName")) or display_name
    remaining = _fraction_or_none(bucket.get("remainingFraction"))
    if remaining is None:
        remaining = _fraction_or_none(bucket.get("remaining_fraction"))
    reset_time = _string_or_none(bucket.get("resetTime")) or _string_or_none(bucket.get("reset_time"))
    quota_type = _string_or_none(bucket.get("quotaType")) or _string_or_none(bucket.get("quota_type"))
    if model_id is None and display_name is None and remaining is None and reset_time is None:
        return None
    return AntigravityQuotaBucket(
        model_id=model_id,
        display_name=display_name,
        remaining_fraction=remaining,
        reset_time=reset_time,
        quota_type=quota_type,
    )


def _parse_quota_metrics(payload: JsonObject) -> tuple[AntigravityQuotaMetric, ...]:
    summary_block = payload.get("summary")
    if summary_block is None:
        summary_block = next(
            (value for key, value in payload.items() if key.lower() == "summary"),
            None,
        )
    if not isinstance(summary_block, list):
        return ()
    metrics: list[AntigravityQuotaMetric] = []
    for item in summary_block:
        if not isinstance(item, Mapping):
            continue
        key = _string_or_none(item.get("key"))
        label = _string_or_none(item.get("label"))
        value = _metric_number_or_none(item.get("value"))
        if key is None or label is None or value is None:
            continue
        unit = _string_or_none(item.get("unit"))
        metrics.append(AntigravityQuotaMetric(key=key, label=label, value=value, unit=unit))
    return tuple(metrics)


def _string_or_none(value: JsonValue | None) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _fraction_or_none(value: JsonValue | None) -> float | None:
    if isinstance(value, bool):
        return None
    number: float | None = None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str) and value.strip():
        try:
            number = float(value.strip())
        except ValueError:
            return None
    if number is None or not math.isfinite(number):
        return None
    return number


def _metric_number_or_none(value: JsonValue | None) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


# -- internal: bounded response reading ---------------------------------------


async def _read_outcome(resp: Any) -> _UpstreamOutcome:
    """Read one response body bounded by ``ANTIGRAVITY_MAX_RESPONSE_BYTES``."""
    text, truncated = await _read_body(resp, max_bytes=ANTIGRAVITY_MAX_RESPONSE_BYTES)
    payload = None if truncated else _parse_json_body(text)
    return _UpstreamOutcome(status=_response_status(resp), payload=payload, truncated=truncated)


async def _read_body(resp: Any, *, max_bytes: int) -> tuple[str, bool]:
    """Read a response body capped at ``max_bytes`` bytes.

    Handles the aiohttp streaming response (bounded ``content.read``), the
    buffered route-transport response (``content`` bytes), and generic duck
    types with ``read()``/``text()``. Returns the decoded text and whether the
    cap cut the body short.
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


def _response_too_large(status: int) -> AntigravityClientError:
    return AntigravityClientError(
        INVALID_RESPONSE_CODE,
        "Antigravity response exceeded the response size limit",
        status,
    )
