"""Isolated Grok subscription billing observation client: GET-only, no inference.

Reads the subscription tariff and quota windows of one account from the Grok
CLI chat proxy -- ``GET /v1/billing?format=credits`` (weekly credits window)
and ``GET /v1/billing`` (monthly window) -- and normalizes them into a frozen
:class:`GrokBillingSnapshot`. Serving counterpart of this observation lives in
:mod:`app.core.clients.grok`; the confirmed upstream mechanism is Sub2API's
``internal/pkg/xai/billing.go``. The exchange never performs inference and
spends no model quota.

Egress and safety follow the catalog client (:func:`app.core.clients.grok.list_grok_models`):
a resolved upstream route via :class:`~app.core.clients.codex.CodexClient`, or
the shared pooled session only with explicit ``allow_direct_egress=True``. The
whole exchange is bounded (15 s, 1 MiB body, identity encoding, strict UTF-8
JSON), redirects are rejected, and only allowlisted plan, usage, period and
balance fields are normalized -- raw payload fields, headers and error
bodies never leave this module.

Credential safety mirrors the catalog client: token values are never logged,
upstream bodies are never echoed into errors (a buggy or hostile endpoint
could reflect credentials), and every failure surfaces as a fixed,
credential-free :class:`GrokUpstreamError` with at most the HTTP status code.
The pinned Grok CLI identity headers are imported from :mod:`app.core.clients.grok`
unchanged; a version bump stays in that constants block.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Any, Final

import aiohttp

from app.core.clients.codex import (
    CodexClient,
    create_codex_session,
    release_codex_response,
)
from app.core.clients.grok import (
    GROK_CLI_CHAT_PROXY_BASE_URL,
    GROK_CLI_CLIENT_IDENTIFIER,
    GROK_CLI_CLIENT_VERSION,
    GROK_CLI_TOKEN_AUTH,
    GROK_CLI_USER_AGENT,
    GROK_TRANSPORT_ERROR_CODE,
    GROK_TRANSPORT_ERROR_MESSAGE,
    GrokUpstreamError,
    _grok_error_from_status,
)
from app.core.clients.http import lease_http_session
from app.core.upstream_proxy import ResolvedUpstreamRoute

GROK_BILLING_WEEKLY_PATH: Final[str] = "/billing?format=credits"
GROK_BILLING_MONTHLY_PATH: Final[str] = "/billing"

# Bounded observation: one total deadline and one body ceiling per snapshot.
GROK_BILLING_TIMEOUT_SECONDS: Final[float] = 15.0
GROK_BILLING_MAX_BYTES: Final[int] = 1024 * 1024
_GROK_BILLING_CHUNK_SIZE: Final[int] = 8192

# Confirmed plan thresholds (cents per month). Any other limit is an
# unrecognized plan and stays None instead of guessing a label.
SUPERGROK_MONTHLY_LIMIT_CENTS: Final[float] = 15000.0
SUPERGROK_HEAVY_MONTHLY_LIMIT_CENTS: Final[float] = 150000.0

_GROK_BILLING_MAX_STAMP_LENGTH: Final[int] = 64

_GROK_BILLING_TOKEN_MESSAGE: Final[str] = "Grok billing observation requires a valid access token"
_GROK_BILLING_INVALID_MESSAGE: Final[str] = "Grok billing response is invalid"
_GROK_BILLING_EMPTY_MESSAGE: Final[str] = "Grok billing response carries no billing information"

BillingWindowName = str

_WEEKLY_FIELDS: Final[tuple[str, ...]] = (
    "usage_percent",
    "period_start",
    "period_end",
    "prepaid_balance",
    "on_demand_cap",
    "on_demand_used",
)
_MONTHLY_FIELDS: Final[tuple[str, ...]] = (
    "plan",
    "monthly_limit_cents",
    "used_cents",
    "used_percent",
    "billing_period_start",
    "billing_period_end",
)


@dataclass(frozen=True, slots=True)
class GrokBillingSnapshot:
    """Normalized, credential-free billing observation of one account.

    Fields carry only the declared plan, usage, period and balance values;
    ``None`` means the window (or the whole refresh) did not report it.
    ``partial`` marks a refresh where at least one window failed, and
    ``failed_windows`` names the failed windows (``"weekly"`` / ``"monthly"``).
    """

    plan: str | None = None
    usage_percent: float | None = None
    used_percent: float | None = None
    monthly_limit_cents: float | None = None
    used_cents: float | None = None
    period_start: str | None = None
    period_end: str | None = None
    billing_period_start: str | None = None
    billing_period_end: str | None = None
    prepaid_balance: float | None = None
    on_demand_cap: float | None = None
    on_demand_used: float | None = None
    partial: bool = False
    failed_windows: tuple[str, ...] = ()


async def get_grok_billing_snapshot(
    *,
    access_token: str,
    route: ResolvedUpstreamRoute | None = None,
    allow_direct_egress: bool = False,
    session: aiohttp.ClientSession | None = None,
    codex_client: CodexClient | None = None,
) -> GrokBillingSnapshot:
    """Read the weekly and monthly billing windows through the resolved route
    or opted-in direct egress.

    Both windows are requested sequentially. When at least one succeeds the
    normalized snapshot of the successful windows is returned; a failed window
    is reported through ``partial`` / ``failed_windows`` (merge with the
    previous snapshot via :func:`merge_grok_billing_snapshots` to keep its
    last success). When both windows fail, a credential-safe
    :class:`GrokUpstreamError` is raised. A supplied ``codex_client`` stays
    owned by the caller; a constructed one is closed when the exchange ends.
    """
    if not access_token or any(not 33 <= ord(char) <= 126 for char in access_token):
        raise GrokUpstreamError("invalid_request", _GROK_BILLING_TOKEN_MESSAGE)
    if route is None and not allow_direct_egress:
        raise GrokUpstreamError(GROK_TRANSPORT_ERROR_CODE, GROK_TRANSPORT_ERROR_MESSAGE)
    headers = _billing_headers(access_token)
    timeout = aiohttp.ClientTimeout(total=GROK_BILLING_TIMEOUT_SECONDS)
    windows: dict[BillingWindowName, GrokBillingSnapshot | None] = {"weekly": None, "monthly": None}
    first_error: GrokUpstreamError | None = None
    try:
        # One total deadline for the whole two-window exchange, including
        # route fallback and body reads.
        async with asyncio.timeout(GROK_BILLING_TIMEOUT_SECONDS):
            if route is not None:
                owns_client = codex_client is None
                active_client = codex_client if codex_client is not None else CodexClient(create_codex_session())
                try:
                    for name, path in _GROK_BILLING_WINDOWS:
                        try:
                            resp = await active_client.request(
                                "GET",
                                f"{GROK_CLI_CHAT_PROXY_BASE_URL}{path}",
                                route=route,
                                headers=headers,
                                timeout=timeout,
                                allow_redirects=False,
                                auto_decompress=False,
                                raise_for_status=False,
                                buffer_response=False,
                            )
                            try:
                                windows[name] = await _read_billing_response(resp)
                            finally:
                                await release_codex_response(resp)
                        except GrokUpstreamError as exc:
                            first_error = first_error or exc
                        except Exception:
                            first_error = first_error or GrokUpstreamError(
                                GROK_TRANSPORT_ERROR_CODE, GROK_TRANSPORT_ERROR_MESSAGE
                            )
                finally:
                    if owns_client:
                        await active_client.close()
            else:
                async with lease_http_session(session) as client_session:
                    for name, path in _GROK_BILLING_WINDOWS:
                        try:
                            async with client_session.get(
                                f"{GROK_CLI_CHAT_PROXY_BASE_URL}{path}",
                                headers=headers,
                                timeout=timeout,
                                allow_redirects=False,
                                auto_decompress=False,
                                raise_for_status=False,
                            ) as resp:
                                windows[name] = await _read_billing_response(resp)
                        except GrokUpstreamError as exc:
                            first_error = first_error or exc
                        except Exception:
                            first_error = first_error or GrokUpstreamError(
                                GROK_TRANSPORT_ERROR_CODE, GROK_TRANSPORT_ERROR_MESSAGE
                            )
    except GrokUpstreamError:
        raise
    except Exception:
        # The transport (including response iteration and cleanup) can expose
        # upstream URLs, credentials or body text in exception messages.
        pass
    weekly, monthly = windows["weekly"], windows["monthly"]
    if weekly is None and monthly is None:
        if first_error is not None:
            raise first_error
        raise GrokUpstreamError(GROK_TRANSPORT_ERROR_CODE, GROK_TRANSPORT_ERROR_MESSAGE) from None
    failed = tuple(name for name in ("weekly", "monthly") if windows[name] is None)
    return _combine_windows(weekly, monthly, failed_windows=failed)


def merge_grok_billing_snapshots(
    previous: GrokBillingSnapshot | None,
    current: GrokBillingSnapshot,
) -> GrokBillingSnapshot:
    """Merge a partial refresh with the previous snapshot by window domain.

    A window that succeeded in ``current`` (absent from
    ``current.failed_windows``) replaces its whole domain; a failed window
    keeps the previous snapshot's last successful values for that domain.
    ``partial`` and ``failed_windows`` always come from ``current``.
    """
    updates: dict[str, Any] = {}
    for window, fields in (("weekly", _WEEKLY_FIELDS), ("monthly", _MONTHLY_FIELDS)):
        if window not in current.failed_windows:
            for field in fields:
                updates[field] = getattr(current, field)
    base = previous if previous is not None else GrokBillingSnapshot()
    return replace(base, **updates, partial=current.partial, failed_windows=current.failed_windows)


_GROK_BILLING_WINDOWS: Final[tuple[tuple[BillingWindowName, str], ...]] = (
    ("weekly", GROK_BILLING_WEEKLY_PATH),
    ("monthly", GROK_BILLING_MONTHLY_PATH),
)


def _billing_headers(access_token: str) -> dict[str, str]:
    """Billing GET headers: OAuth bearer, pinned public Grok CLI identity, JSON."""
    return {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "User-Agent": GROK_CLI_USER_AGENT,
        "X-XAI-Token-Auth": GROK_CLI_TOKEN_AUTH,
        "x-grok-client-version": GROK_CLI_CLIENT_VERSION,
        "x-grok-client-identifier": GROK_CLI_CLIENT_IDENTIFIER,
    }


async def _read_billing_response(resp: Any) -> GrokBillingSnapshot:
    status = _response_status(resp)
    if not 200 <= status < 300:
        # The body is never read: a redirect or error body could reflect
        # credentials, and only the fixed per-status message surfaces.
        raise _grok_error_from_status(status, "")
    encoding = resp.headers.get("Content-Encoding", "identity").strip().lower()
    if encoding != "identity":
        raise GrokUpstreamError("invalid_response", _GROK_BILLING_INVALID_MESSAGE, status)
    raw = bytearray()
    async for chunk in resp.content.iter_chunked(_GROK_BILLING_CHUNK_SIZE):
        if len(raw) + len(chunk) > GROK_BILLING_MAX_BYTES:
            raise GrokUpstreamError("invalid_response", _GROK_BILLING_INVALID_MESSAGE, status)
        raw.extend(chunk)
    try:
        document = json.loads(
            raw.decode("utf-8"), parse_constant=_reject_billing_constant, object_pairs_hook=_unique_billing_object
        )
        config = document["config"]
        if not isinstance(config, dict):
            raise ValueError
        snapshot = _billing_snapshot_from_config(config)
    except (ValueError, RecursionError, KeyError, TypeError):
        raise GrokUpstreamError("invalid_response", _GROK_BILLING_INVALID_MESSAGE, status) from None
    if snapshot is None:
        raise GrokUpstreamError("invalid_response", _GROK_BILLING_EMPTY_MESSAGE, status)
    return snapshot


def _unique_billing_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _reject_billing_constant(_value: str) -> None:
    raise ValueError


def _billing_snapshot_from_config(config: dict[str, Any]) -> GrokBillingSnapshot | None:
    """Normalize the allowlisted ``config`` fields, else ``None`` when the
    response carries no billing information at all (a non-informative config
    is a failed window, not a snapshot of zeros)."""
    monthly_limit = _money(config.get("monthlyLimit"))
    used = _money(config.get("used"))
    used_percent: float | None = None
    if monthly_limit is not None and monthly_limit > 0 and used is not None:
        used_percent = min(used, monthly_limit) / monthly_limit * 100
    period = config.get("currentPeriod")
    period_start = period_end = None
    if isinstance(period, dict):
        period_start = billing_period_stamp(period.get("start"))
        period_end = billing_period_stamp(period.get("end"))
    snapshot = GrokBillingSnapshot(
        plan=_plan(monthly_limit),
        usage_percent=_finite_number(config.get("creditUsagePercent")),
        used_percent=used_percent,
        monthly_limit_cents=monthly_limit,
        used_cents=used,
        period_start=period_start,
        period_end=period_end,
        billing_period_start=billing_period_stamp(config.get("billingPeriodStart")),
        billing_period_end=billing_period_stamp(config.get("billingPeriodEnd")),
        prepaid_balance=_money(config.get("prepaidBalance")),
        on_demand_cap=_money(config.get("onDemandCap")),
        on_demand_used=_money(config.get("onDemandUsed")),
    )
    reported = (
        snapshot.usage_percent,
        snapshot.period_start,
        snapshot.period_end,
        snapshot.monthly_limit_cents,
        snapshot.used_cents,
        snapshot.billing_period_start,
        snapshot.billing_period_end,
        snapshot.prepaid_balance,
        snapshot.on_demand_cap,
        snapshot.on_demand_used,
    )
    if all(value is None for value in reported):
        return None
    return snapshot


def _combine_windows(
    weekly: GrokBillingSnapshot | None,
    monthly: GrokBillingSnapshot | None,
    *,
    failed_windows: tuple[str, ...],
) -> GrokBillingSnapshot:
    """Overlay the monthly window's domain fields onto the weekly snapshot.

    Absolute prepaid / on-demand values usually ride the weekly credits
    response; the monthly response may fill them in when the credits window
    omitted them.
    """
    if monthly is None:
        assert weekly is not None
        return replace(weekly, partial=True, failed_windows=failed_windows)
    if weekly is None:
        return replace(monthly, partial=True, failed_windows=failed_windows)
    merged = replace(weekly, failed_windows=())
    for field in _MONTHLY_FIELDS:
        merged = replace(merged, **{field: getattr(monthly, field)})
    for field in ("prepaid_balance", "on_demand_cap", "on_demand_used"):
        if getattr(merged, field) is None:
            merged = replace(merged, **{field: getattr(monthly, field)})
    return replace(merged, partial=bool(failed_windows), failed_windows=failed_windows)


def _plan(monthly_limit_cents: float | None) -> str | None:
    if monthly_limit_cents is None:
        return None
    limit = round(monthly_limit_cents)
    if limit == round(SUPERGROK_MONTHLY_LIMIT_CENTS):
        return "SuperGrok"
    if limit == round(SUPERGROK_HEAVY_MONTHLY_LIMIT_CENTS):
        return "SuperGrok Heavy"
    return None


def _money(value: Any) -> float | None:
    """Absolute money in its raw forms: number, numeric string, or ``{"val": N}``."""
    if isinstance(value, dict):
        if len(value) != 1 or "val" not in value:
            return None
        value = value["val"]
    return _finite_number(value)


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    number: float | None = None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    if number is None or not math.isfinite(number):
        return None
    return number


def billing_period_stamp(value: object) -> str | None:
    """Keep calendar days distinct from instants with an explicit UTC offset."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > _GROK_BILLING_MAX_STAMP_LENGTH:
        return None
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            return date.fromisoformat(text).isoformat()
        if re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?"
            r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
            text,
        ):
            datetime.fromisoformat(text)
            return text
    except ValueError:
        return None
    return None


def _response_status(resp: Any) -> int:
    return int(getattr(resp, "status_code", getattr(resp, "status", 0)) or 0)
