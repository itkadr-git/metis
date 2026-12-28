"""Cursor personal identity, model discovery, API-key exchange, IDE token refresh and usage."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field, replace
from typing import Annotated, Final, Never, Protocol, TypedDict

import aiohttp
from aiohttp_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError
from multidict import CIMultiDict
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from app.core.clients.codex import (
    CodexClient,
    CodexTransportError,
    create_codex_session,
    release_codex_response,
    require_route_or_direct_egress_opt_in,
)
from app.core.clients.http import lease_http_session, without_default_authorization
from app.core.types import JsonObject, JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.request_id import get_request_id

logger = logging.getLogger(__name__)

CURSOR_BASE_URL: Final = "https://api2.cursor.sh"
CURSOR_EXCHANGE_PATH: Final = "/auth/exchange_user_api_key"
CURSOR_OAUTH_TOKEN_PATH: Final = "/oauth/token"
CURSOR_USAGE_PATH: Final = "/aiserver.v1.DashboardService/GetCurrentPeriodUsage"
CURSOR_PUBLIC_CLIENT_ID: Final = "KbZUR41cY7W6zRSdpSUJ7I7mLYBKOCmB"
CURSOR_CONNECT_PROTOCOL_VERSION: Final = "1"
CURSOR_RESPONSE_MAX_BYTES: Final = 64 * 1024
_CURSOR_CATALOG_MAX_BYTES: Final = 256 * 1024
_CURSOR_CATALOG_MAX_ITEMS: Final = 512
# Match the public model source grammar; this client returns the unprefixed upstream ID.
_CURSOR_MODEL_ID_PREFIX: Final = "cursor/"
_CURSOR_MODEL_SLUG = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
_CURSOR_MODEL_SLUG_MAX_LENGTH: Final = 255 - len(_CURSOR_MODEL_ID_PREFIX)
_CURSOR_READ_CHUNK_BYTES: Final = 4096
_CURSOR_TIMEOUT_SECONDS: Final = 30.0
_CURSOR_MAX_SAFE_INT: Final = 9_007_199_254_740_991
_SafeInt = Annotated[int, Field(ge=-_CURSOR_MAX_SAFE_INT, le=_CURSOR_MAX_SAFE_INT)]

_CONNECT_CODES: Final = frozenset(
    {
        "canceled",
        "unknown",
        "invalid_argument",
        "deadline_exceeded",
        "not_found",
        "already_exists",
        "permission_denied",
        "resource_exhausted",
        "failed_precondition",
        "aborted",
        "out_of_range",
        "unimplemented",
        "internal",
        "unavailable",
        "data_loss",
        "unauthenticated",
    }
)
_OAUTH_CODES: Final = frozenset(
    {
        "invalid_request",
        "invalid_client",
        "invalid_grant",
        "unauthorized_client",
        "unsupported_grant_type",
        "invalid_scope",
    }
)


class CursorClientError(Exception):
    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class CursorUser:
    user_id: int
    email: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class CursorExchangeResult:
    access_token: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class CursorTokenRefreshResult:
    access_token: str | None = field(default=None, repr=False)
    id_token: str | None = field(default=None, repr=False)
    should_logout: bool = False


class _UsageBlock(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, validate_by_name=True, strict=True, frozen=True, allow_inf_nan=False
    )


class CursorPlanUsage(_UsageBlock):
    total_spend: _SafeInt | None = None
    included_spend: _SafeInt | None = None
    bonus_spend: _SafeInt | None = None
    remaining: _SafeInt | None = None
    limit: _SafeInt | None = None
    remaining_bonus: bool | None = None
    bonus_tooltip: str | None = Field(default=None, repr=False)
    auto_percent_used: float | None = None
    api_percent_used: float | None = None
    total_percent_used: float | None = None


class CursorSpendLimitUsage(_UsageBlock):
    total_spend: _SafeInt | None = None
    pooled_limit: _SafeInt | None = None
    pooled_used: _SafeInt | None = None
    pooled_remaining: _SafeInt | None = None
    individual_limit: _SafeInt | None = None
    individual_used: _SafeInt | None = None
    individual_remaining: _SafeInt | None = None
    limit_type: str | None = Field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class CursorUsageSnapshot:
    plan_usage: CursorPlanUsage
    billing_cycle_start_ms: int | None = None
    billing_cycle_end_ms: int | None = None
    spend_limit_usage: CursorSpendLimitUsage | None = None
    enabled: bool | None = None
    display_message: str | None = field(default=None, repr=False)
    display_threshold: int | None = None
    auto_model_selected_display_message: str | None = field(default=None, repr=False)
    named_model_selected_display_message: str | None = field(default=None, repr=False)


async def fetch_user(
    *,
    api_key: str,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> CursorUser:
    data, status = await _request_json(
        "https://api.cursor.com/v1/me",
        operation="Cursor user verification",
        headers={"Accept": "application/json", "Authorization": f"Bearer {api_key}"},
        payload=None,
        oauth=False,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
    )
    user_id = data.get("userId")
    if type(user_id) is not int or not 0 < user_id <= _CURSOR_MAX_SAFE_INT:
        raise CursorClientError("cursor_user_identity_required", "Cursor requires a personal user API key", status)
    email = data.get("userEmail")
    if not (
        isinstance(email, str)
        and len(email) <= 320
        and email.isprintable()
        and api_key not in email
        and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
    ):
        email = None
    return CursorUser(user_id, email)


async def list_cursor_models(
    *,
    api_key: str,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> tuple[str, ...]:
    """Return canonical upstream base IDs in catalog order."""
    try:
        data, status = await _request_json(
            "https://api.cursor.com/v1/models",
            operation="Cursor model discovery",
            headers={"Accept": "application/json", "Authorization": f"Bearer {api_key}"},
            payload=None,
            oauth=False,
            session=session,
            route=route,
            codex_client=codex_client,
            allow_direct_egress=allow_direct_egress,
            response_max_bytes=_CURSOR_CATALOG_MAX_BYTES,
        )
    except ValueError:
        raise CursorClientError(
            "egress_not_allowed", "Direct Cursor model discovery requires allow_direct_egress=True"
        ) from None

    items = data.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= _CURSOR_CATALOG_MAX_ITEMS:
        raise _invalid_response("Cursor model discovery returned an invalid inventory", status)
    models: list[str] = []
    seen: set[str] = set()
    credential = api_key.lower()
    for item in items:
        if not isinstance(item, dict):
            raise _invalid_response("Cursor model discovery returned an invalid item", status)
        model_id = item.get("id")
        if (
            not isinstance(model_id, str)
            or len(model_id) > _CURSOR_MODEL_SLUG_MAX_LENGTH
            or not _CURSOR_MODEL_SLUG.fullmatch(model_id)
            or credential in f"{_CURSOR_MODEL_ID_PREFIX}{model_id}".lower()
        ):
            raise _invalid_response("Cursor model discovery returned an invalid model ID", status)
        if model_id in seen:
            raise _invalid_response("Cursor model discovery returned a duplicate model ID", status)
        seen.add(model_id)
        if not _catalog_requires_max(item.get("variants", []), status):
            models.append(model_id)
    if not models:
        raise _invalid_response("Cursor model discovery returned no eligible IDs", status)
    return tuple(models)


def _catalog_requires_max(variants: JsonValue, status: int) -> bool:
    if not isinstance(variants, list):
        raise _invalid_response("Cursor model discovery returned invalid variants", status)
    has_standard = not variants
    has_max_default = False
    for variant in variants:
        if not isinstance(variant, dict):
            raise _invalid_response("Cursor model discovery returned invalid variants", status)
        is_max = variant.get("isMaxMode", False)
        is_default = variant.get("isDefault", False)
        if not isinstance(is_max, bool) or not isinstance(is_default, bool):
            raise _invalid_response("Cursor model discovery returned invalid variant flags", status)
        has_standard |= not is_max
        has_max_default |= is_max and is_default
    return not has_standard or has_max_default


async def exchange_user_api_key(
    *,
    api_key: str,
    base_url: str | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> CursorExchangeResult:
    data, status = await _post_json(
        CURSOR_EXCHANGE_PATH,
        operation="Cursor API key exchange",
        credential=api_key,
        base_url=base_url,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
    )
    token = data.get("accessToken")
    if not isinstance(token, str) or not token.strip():
        raise _invalid_response("Cursor exchange response is missing accessToken", status)
    return CursorExchangeResult(access_token=token)


async def refresh_ide_token(
    *,
    refresh_token: str,
    base_url: str | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> CursorTokenRefreshResult:
    data, status = await _post_json(
        CURSOR_OAUTH_TOKEN_PATH,
        operation="Cursor IDE token refresh",
        credential=refresh_token,
        base_url=base_url,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
    )
    should_logout = data.get("shouldLogout", False)
    if not isinstance(should_logout, bool):
        raise _invalid_response("Cursor refresh response has invalid shouldLogout", status)
    access_token = data.get("access_token")
    id_token = data.get("id_token")
    if not should_logout and (not isinstance(access_token, str) or not access_token.strip()):
        raise _invalid_response("Cursor refresh response is missing access_token", status)
    return CursorTokenRefreshResult(
        access_token=access_token if isinstance(access_token, str) else None,
        id_token=id_token if isinstance(id_token, str) else None,
        should_logout=should_logout,
    )


async def fetch_current_period_usage(
    *,
    access_token: str,
    base_url: str | None = None,
    session: aiohttp.ClientSession | None = None,
    route: ResolvedUpstreamRoute | None = None,
    codex_client: CodexClient | None = None,
    allow_direct_egress: bool = False,
) -> CursorUsageSnapshot:
    data, status = await _post_json(
        CURSOR_USAGE_PATH,
        operation="Cursor usage fetch",
        credential=access_token,
        base_url=base_url,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
    )
    try:
        plan = CursorPlanUsage.model_validate(data.get("planUsage"))
    except (ValidationError, OverflowError):
        raise _invalid_response("Cursor usage response is missing or has invalid planUsage", status) from None
    spend = None
    if isinstance(spend_data := data.get("spendLimitUsage"), dict):
        try:
            spend = CursorSpendLimitUsage.model_validate(spend_data)
        except ValidationError:
            pass
    return CursorUsageSnapshot(
        plan_usage=plan,
        billing_cycle_start_ms=_cycle_bound(data.get("billingCycleStart")),
        billing_cycle_end_ms=_cycle_bound(data.get("billingCycleEnd")),
        spend_limit_usage=spend,
        enabled=enabled if isinstance(enabled := data.get("enabled"), bool) else None,
        display_message=_optional_text(data.get("displayMessage")),
        display_threshold=threshold if type(threshold := data.get("displayThreshold")) is int else None,
        auto_model_selected_display_message=_optional_text(data.get("autoModelSelectedDisplayMessage")),
        named_model_selected_display_message=_optional_text(data.get("namedModelSelectedDisplayMessage")),
    )


def _cycle_bound(value: JsonValue) -> int | None:
    parsed = None
    if type(value) is int:
        parsed = value
    elif isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value):
        try:
            parsed = int(value)
        except ValueError:
            pass
    return parsed if parsed is not None and abs(parsed) <= 8_640_000_000_000_000 else None


def _optional_text(value: JsonValue) -> str | None:
    return value if isinstance(value, str) else None


def _connect_json_headers(credential: str | None) -> dict[str, str]:
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if credential is not None:
        headers["Authorization"] = f"Bearer {credential}"
        headers["Connect-Protocol-Version"] = CURSOR_CONNECT_PROTOCOL_VERSION
    if request_id := get_request_id():
        headers["x-request-id"] = request_id
    return headers


def _invalid_response(message: str, status: int) -> CursorClientError:
    return CursorClientError("invalid_response", message, status)


def _error_code(data: JsonObject | None, status: int, *, oauth: bool) -> str:
    code = data.get("error" if oauth else "code") if data is not None else None
    allowed = _OAUTH_CODES if oauth else _CONNECT_CODES
    return code if isinstance(code, str) and code in allowed else f"http_{status}"


class _BoundedContent(Protocol):
    async def read(self, size: int, /) -> bytes: ...

    def at_eof(self) -> bool: ...


class _StreamingResponse(Protocol):
    @property
    def status(self) -> int: ...

    @property
    def content(self) -> _BoundedContent: ...


class _NonJSONConstant(ValueError):
    pass


def _reject_json_constant(_: str) -> Never:
    raise _NonJSONConstant


async def _read_json(response: _StreamingResponse, *, max_bytes: int) -> JsonObject | None:
    body = bytearray()
    while remaining := max_bytes - len(body):
        chunk = await response.content.read(min(remaining, _CURSOR_READ_CHUNK_BYTES))
        if not chunk:
            break
        body.extend(chunk)
    else:
        if not response.content.at_eof() and await response.content.read(1):
            raise _invalid_response("Cursor response exceeds the size limit", response.status)
    try:
        data = json.loads(body, parse_constant=_reject_json_constant)
    except _NonJSONConstant:
        raise _invalid_response("Cursor response contains invalid JSON", response.status) from None
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


async def _strip_authorization(
    request: aiohttp.ClientRequest, handler: aiohttp.ClientHandlerType
) -> aiohttp.ClientResponse:
    # skip_auto_headers does not remove headers merged from the session or netrc.
    request.headers.popall(aiohttp.hdrs.AUTHORIZATION, None)
    if request.proxy_headers is not None:
        proxy_headers = CIMultiDict(request.proxy_headers)
        proxy_headers.popall(aiohttp.hdrs.AUTHORIZATION, None)
        request.proxy_headers = proxy_headers
    return await handler(request)


class _RequestBody(TypedDict, total=False):
    json: dict[str, str]


def _request_body(payload: dict[str, str] | None) -> _RequestBody:
    return {"json": payload} if payload is not None else {}


class _RefreshRequestOptions(TypedDict, total=False):
    skip_auto_headers: set[str]
    middlewares: tuple[aiohttp.ClientMiddlewareType, ...]


async def _post_json(
    path: str,
    *,
    operation: str,
    credential: str,
    base_url: str | None,
    session: aiohttp.ClientSession | None,
    route: ResolvedUpstreamRoute | None,
    codex_client: CodexClient | None,
    allow_direct_egress: bool,
) -> tuple[JsonObject, int]:
    url = f"{(base_url or CURSOR_BASE_URL).rstrip('/')}{path}"
    oauth = path == CURSOR_OAUTH_TOKEN_PATH
    headers = _connect_json_headers(None if oauth else credential)
    payload = (
        {"grant_type": "refresh_token", "client_id": CURSOR_PUBLIC_CLIENT_ID, "refresh_token": credential}
        if oauth
        else {}
    )
    return await _request_json(
        url,
        operation=operation,
        headers=headers,
        payload=payload,
        oauth=oauth,
        session=session,
        route=route,
        codex_client=codex_client,
        allow_direct_egress=allow_direct_egress,
    )


async def _request_json(
    url: str,
    *,
    operation: str,
    headers: dict[str, str],
    payload: dict[str, str] | None,
    oauth: bool,
    session: aiohttp.ClientSession | None,
    route: ResolvedUpstreamRoute | None,
    codex_client: CodexClient | None,
    allow_direct_egress: bool,
    response_max_bytes: int = CURSOR_RESPONSE_MAX_BYTES,
) -> tuple[JsonObject, int]:
    require_route_or_direct_egress_opt_in(route=route, allow_direct_egress=allow_direct_egress, operation=operation)
    timeout = aiohttp.ClientTimeout(total=_CURSOR_TIMEOUT_SECONDS)
    refresh_options: _RefreshRequestOptions = (
        {"skip_auto_headers": {aiohttp.hdrs.AUTHORIZATION}, "middlewares": (_strip_authorization,)} if oauth else {}
    )
    status = None
    try:
        async with asyncio.timeout(_CURSOR_TIMEOUT_SECONDS):
            if route is None:
                async with (
                    lease_http_session(session) as active_session,
                    (
                        without_default_authorization(active_session) if oauth else nullcontext(active_session)
                    ) as request_session,
                ):
                    request = request_session.get if payload is None else request_session.post
                    async with request(
                        url,
                        headers=headers,
                        timeout=timeout,
                        allow_redirects=False,
                        raise_for_status=False,
                        **_request_body(payload),
                        **refresh_options,
                    ) as response:
                        status = response.status
                        data = await _read_json(response, max_bytes=response_max_bytes)
            else:
                if route.fallbacks:
                    route = replace(route, fallbacks=())
                async with _routed_request(
                    codex_client, route, url, payload, headers, timeout, refresh_options
                ) as response:
                    status = response.status
                    data = await _read_json(response, max_bytes=response_max_bytes)
    except (
        aiohttp.ClientError,
        CodexTransportError,
        ProxyConnectionError,
        ProxyError,
        ProxyTimeoutError,
        RuntimeError,
        TimeoutError,
        ValueError,
    ) as exc:
        logger.warning(
            "%s request_id=%s status=%s error_type=%s", operation, get_request_id(), status, type(exc).__name__
        )
        raise CursorClientError(
            "transport_error", "Could not reach Cursor; check network/proxy egress", status
        ) from None
    if not 200 <= status < 300:
        logger.warning("%s request_id=%s status=%s", operation, get_request_id(), status)
        raise CursorClientError(_error_code(data, status, oauth=oauth), f"{operation} failed", status)
    if data is None:
        raise _invalid_response(f"{operation} returned invalid JSON", status)
    return data, status


@asynccontextmanager
async def _routed_request(
    client: CodexClient | None,
    route: ResolvedUpstreamRoute,
    url: str,
    payload: dict[str, str] | None,
    headers: dict[str, str],
    timeout: aiohttp.ClientTimeout,
    refresh_options: _RefreshRequestOptions,
) -> AsyncGenerator[_StreamingResponse]:
    active_client = client if client is not None else CodexClient(create_codex_session())
    try:
        response = await active_client.request(
            "GET" if payload is None else "POST",
            url,
            route=route,
            **_request_body(payload),
            headers=headers,
            timeout=timeout,
            buffer_response=False,
            allow_redirects=False,
            raise_for_status=False,
            strip_default_authorization=bool(refresh_options),
            **refresh_options,
        )
        try:
            yield response
        finally:
            await release_codex_response(response)
    finally:
        if client is None:
            await active_client.close()
