from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import datetime

from app.core.auth import AuthFile, OpenAIAuthClaims, extract_id_token_claims
from app.core.clients.oauth import DeviceCode, OAuthError, OAuthTokens, exchange_device_token, request_device_code
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.time import utcnow
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore


class LocalDeviceOAuthFlow:
    def __init__(
        self,
        store: LocalAutologinStore,
        *,
        request_code: Callable[..., Awaitable[DeviceCode]] = request_device_code,
        exchange_code: Callable[..., Awaitable[OAuthTokens | None]] = exchange_device_token,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._request_code = request_code
        self._exchange_code = exchange_code
        self._clock = clock
        self._sleep = sleep

    def _owns(self, n: int, attempt_id: str) -> bool:
        return self._store.current_attempt() == {"n": n, "attempt_id": attempt_id}

    async def start(
        self,
        n: int,
        attempt_id: str,
        *,
        route: ResolvedUpstreamRoute | None = None,
        allow_direct_egress: bool = False,
    ) -> DeviceCode:
        if not self._owns(n, attempt_id):
            raise LocalAutologinConflictError("Autologin attempt is no longer owned")
        device = await self._request_code(route=route, allow_direct_egress=allow_direct_egress)
        expires_at = self._clock() + device.expires_in_seconds
        published = self._store.heartbeat_attempt(
            n,
            attempt_id,
            step="device_code",
            verification_url=device.verification_url,
            user_code=device.user_code,
            expires_at=expires_at,
        )
        if not published:
            raise LocalAutologinConflictError("Autologin attempt is no longer owned")
        return device

    async def poll(
        self,
        n: int,
        attempt_id: str,
        device: DeviceCode,
        *,
        route: ResolvedUpstreamRoute | None = None,
        allow_direct_egress: bool = False,
    ) -> bytes:
        stored_expiry = self._store.load_state(n).get("expires_at")
        expires_at = (
            float(stored_expiry)
            if isinstance(stored_expiry, (int, float)) and not isinstance(stored_expiry, bool)
            else self._clock() + device.expires_in_seconds
        )
        while self._clock() < expires_at:
            if not self._store.heartbeat_attempt(n, attempt_id, step="device_poll"):
                raise LocalAutologinConflictError("Autologin attempt is no longer owned")
            tokens = await self._exchange_code(
                device_auth_id=device.device_auth_id,
                user_code=device.user_code,
                route=route,
                allow_direct_egress=allow_direct_egress,
            )
            if tokens is not None:
                if not self._owns(n, attempt_id):
                    raise LocalAutologinConflictError("Autologin attempt is no longer owned")
                return auth_file_bytes(tokens)
            await self._sleep(max(0, device.interval_seconds))
        raise OAuthError("device_code_expired", "Device code expired")


def auth_file_bytes(tokens: OAuthTokens, *, now: datetime | None = None) -> bytes:
    claims = extract_id_token_claims(tokens.id_token)
    auth_claims = claims.auth or OpenAIAuthClaims()
    account_id = auth_claims.chatgpt_account_id or claims.chatgpt_account_id
    auth = AuthFile.model_validate(
        {
            "tokens": {
                "idToken": tokens.id_token,
                "accessToken": tokens.access_token,
                "refreshToken": tokens.refresh_token,
                "accountId": account_id,
            },
            "lastRefreshAt": now or utcnow(),
        }
    )
    return auth.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8")
