"""Bounded GitHub device OAuth and identity checks for Copilot onboarding."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Final
from urllib.parse import quote, urlencode

import aiohttp
from aiohttp_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr, ValidationError

from app.core.clients.http import _safe_json, lease_http_session
from app.core.types import JsonObject, JsonValue
from app.core.utils.time import to_utc_naive

_DEVICE_CODE_URL: Final[str] = "https://github.com/login/device/code"
_TOKEN_URL: Final[str] = "https://github.com/login/oauth/access_token"
_USER_URL: Final[str] = "https://api.github.com/user"
_ORGS_URL: Final[str] = "https://api.github.com/user/orgs"
_SCOPE: Final[str] = "read:user user:email read:org"
_GRANT_TYPE: Final[str] = "urn:ietf:params:oauth:grant-type:device_code"
_TIMEOUT_SECONDS: Final[float] = 30.0
_DEFAULT_INTERVAL: Final[int] = 5
_DEFAULT_EXPIRY: Final[int] = 600
_TRANSPORT_MESSAGE: Final[str] = "Could not reach GitHub; check network/proxy egress"
_ERROR_MESSAGES: Final[dict[str, str]] = {
    "authorization_pending": "GitHub authorization is still pending",
    "slow_down": "GitHub authorization polling is too fast",
    "access_denied": "GitHub authorization was denied",
    "expired_token": "GitHub device code expired",
    "invalid_grant": "GitHub authorization grant was rejected",
    "invalid_client": "GitHub OAuth client was rejected",
    "invalid_request": "GitHub OAuth request was rejected",
    "unauthorized_client": "GitHub OAuth client is not authorized for this grant",
    "unsupported_grant_type": "GitHub OAuth grant type is unsupported",
}


class CopilotOAuthError(Exception):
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
    interval_seconds: int
    expires_in_seconds: int


@dataclass(frozen=True, slots=True)
class CopilotDevicePending:
    slow_down: bool = False


@dataclass(frozen=True, slots=True)
class CopilotToken:
    access_token: str
    expires_at: datetime | None


@dataclass(frozen=True, slots=True)
class CopilotUser:
    id: int
    login: str
    display_name: str | None
    email: str | None


class _DevicePayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    device_code: StrictStr | None = None
    user_code: StrictStr | None = None
    verification_uri: StrictStr | None = None
    verification_uri_complete: StrictStr | None = None
    interval: StrictInt | None = None
    expires_in: StrictInt | None = None
    error: StrictStr | None = None


class _TokenPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    access_token: StrictStr | None = None
    expires_in: StrictInt | None = None
    error: StrictStr | None = None


def next_copilot_poll_interval(base: int, slow_down_count: int) -> int:
    return base + max(slow_down_count, 0) * 5


def _oauth_error(code: str, status: int | None = None) -> CopilotOAuthError:
    resolved = code if code in _ERROR_MESSAGES else (f"http_{status}" if status else "invalid_response")
    return CopilotOAuthError(resolved, _ERROR_MESSAGES.get(resolved, "GitHub OAuth request failed"), status)


async def _post_form(url: str, payload: dict[str, str]) -> tuple[int, JsonObject]:
    body = urlencode(payload, quote_via=quote)
    headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    try:
        async with lease_http_session(None) as session:
            async with session.post(
                url, data=body, headers=headers, timeout=aiohttp.ClientTimeout(total=_TIMEOUT_SECONDS)
            ) as response:
                return response.status, await _safe_json(response)
    except (aiohttp.ClientError, asyncio.TimeoutError, ProxyConnectionError, ProxyError, ProxyTimeoutError):
        raise CopilotOAuthError("transport_error", _TRANSPORT_MESSAGE) from None


async def _get_json(url: str, access_token: str) -> JsonValue:
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/vnd.github+json"}
    try:
        async with lease_http_session(None) as session:
            async with session.get(
                url, headers=headers, timeout=aiohttp.ClientTimeout(total=_TIMEOUT_SECONDS)
            ) as response:
                if response.status >= 400:
                    raise CopilotOAuthError(f"http_{response.status}", "GitHub identity proof failed", response.status)
                try:
                    return await response.json(content_type=None)
                except Exception:
                    raise CopilotOAuthError("invalid_response", "GitHub identity proof is invalid") from None
    except (aiohttp.ClientError, asyncio.TimeoutError, ProxyConnectionError, ProxyError, ProxyTimeoutError):
        raise CopilotOAuthError("transport_error", _TRANSPORT_MESSAGE) from None


async def request_copilot_device_code(client_id: str) -> CopilotDeviceCode:
    status, data = await _post_form(_DEVICE_CODE_URL, {"client_id": client_id, "scope": _SCOPE})
    error = data.get("error")
    if status >= 400 or isinstance(error, str):
        raise _oauth_error(error if isinstance(error, str) else "", status)
    try:
        payload = _DevicePayload.model_validate(data)
    except ValidationError:
        raise CopilotOAuthError("invalid_response", "GitHub device authorization response is invalid") from None
    verification_url = payload.verification_uri_complete or payload.verification_uri
    if not payload.device_code or not payload.user_code or not verification_url:
        raise CopilotOAuthError("invalid_response", "GitHub device authorization response is incomplete")
    return CopilotDeviceCode(
        device_code=payload.device_code,
        user_code=payload.user_code,
        verification_url=verification_url,
        interval_seconds=payload.interval if payload.interval and payload.interval > 0 else _DEFAULT_INTERVAL,
        expires_in_seconds=payload.expires_in if payload.expires_in and payload.expires_in > 0 else _DEFAULT_EXPIRY,
    )


async def poll_copilot_device_token(client_id: str, device_code: str) -> CopilotToken | CopilotDevicePending:
    status, data = await _post_form(
        _TOKEN_URL,
        {"client_id": client_id, "device_code": device_code, "grant_type": _GRANT_TYPE},
    )
    error = data.get("error")
    if error in {"authorization_pending", "slow_down"}:
        return CopilotDevicePending(slow_down=error == "slow_down")
    if isinstance(error, str):
        raise _oauth_error(error, status)
    if status >= 400:
        raise _oauth_error("", status)
    try:
        payload = _TokenPayload.model_validate(data)
    except ValidationError:
        raise CopilotOAuthError("invalid_response", "GitHub token response is invalid") from None
    if not payload.access_token:
        raise CopilotOAuthError("invalid_response", "GitHub token response is incomplete")
    expires_at = (
        to_utc_naive(datetime.now(timezone.utc)) + timedelta(seconds=payload.expires_in)
        if payload.expires_in is not None and payload.expires_in > 0
        else None
    )
    return CopilotToken(access_token=payload.access_token, expires_at=expires_at)


async def fetch_copilot_user(access_token: str) -> CopilotUser:
    data = await _get_json(_USER_URL, access_token)
    if not isinstance(data, dict):
        raise CopilotOAuthError("invalid_response", "GitHub user proof is invalid")
    user_id = data.get("id")
    if not isinstance(user_id, int) or isinstance(user_id, bool):
        raise CopilotOAuthError("invalid_response", "GitHub user proof is invalid")
    login = data.get("login")
    if not isinstance(login, str) or not login.strip():
        raise CopilotOAuthError("invalid_response", "GitHub user proof is incomplete")
    name = data.get("name")
    email = data.get("email")
    return CopilotUser(
        id=user_id,
        login=login,
        display_name=name if isinstance(name, str) and name.strip() else login,
        email=email if isinstance(email, str) and email.strip() else None,
    )


async def list_copilot_organizations(access_token: str) -> set[str]:
    data = await _get_json(_ORGS_URL, access_token)
    if not isinstance(data, list) or len(data) > 100:
        raise CopilotOAuthError("invalid_response", "GitHub organization proof is invalid")
    organizations: set[str] = set()
    for row in data:
        if not isinstance(row, dict):
            raise CopilotOAuthError("invalid_response", "GitHub organization proof is invalid")
        login = row.get("login")
        if not isinstance(login, str) or not login.strip():
            raise CopilotOAuthError("invalid_response", "GitHub organization proof is invalid")
        organizations.add(login)
    return organizations
