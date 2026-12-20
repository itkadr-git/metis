from __future__ import annotations

import json
import os
from typing import Any

import aiohttp

from app.core.clients.http import lease_http_session

_MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class AutologinConfigurationError(Exception):
    pass


class AutologinTransportError(Exception):
    pass


class AutologinUpstreamError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class AutologinClient:
    def __init__(self, base_url: str | None, token: str | None) -> None:
        self._base_url = (base_url or "").rstrip("/")
        self._token = token or ""

    @classmethod
    def from_settings(cls) -> AutologinClient:
        if os.environ.get("AUTOLOGIN_BACKEND") == "internal":
            from app.modules.autologin.local.client import LocalAutologinClient
            from app.modules.autologin.local.store import LocalAutologinStore

            return LocalAutologinClient(LocalAutologinStore.from_settings())
        token = os.environ.get("AUTOLOGIN_API_TOKEN")
        token_file = os.environ.get("AUTOLOGIN_API_TOKEN_FILE")
        if token_file:
            try:
                with open(token_file) as file:
                    token = file.read().strip()
            except OSError:
                token = None
        return cls(os.environ.get("AUTOLOGIN_API_BASE_URL"), token)

    @property
    def configured(self) -> bool:
        return bool(self._base_url and self._token)

    async def request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        query: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        if not self.configured:
            raise AutologinConfigurationError("Autologin connector is not configured")
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        timeout = aiohttp.ClientTimeout(total=30)
        try:
            async with lease_http_session() as session:
                async with session.request(
                    method,
                    f"{self._base_url}{path}",
                    json=payload,
                    params=query,
                    headers=headers,
                    timeout=timeout,
                ) as response:
                    chunks = []
                    size = 0
                    while True:
                        chunk = await response.content.read(64 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > _MAX_RESPONSE_BYTES:
                            raise AutologinTransportError("Autologin connector response is too large")
                        chunks.append(chunk)
                    raw = b"".join(chunks)
                    if response.status >= 400:
                        raise AutologinUpstreamError(response.status, _upstream_message(raw, response.status))
        except (AutologinUpstreamError, AutologinTransportError):
            raise
        except (aiohttp.ClientError, OSError, TimeoutError) as exc:
            raise AutologinTransportError("Autologin connector is unreachable") from exc
        try:
            result = json.loads(raw or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise AutologinTransportError("Autologin connector returned invalid JSON") from exc
        if not isinstance(result, dict):
            raise AutologinTransportError("Autologin connector returned an invalid response")
        return result


def _upstream_message(raw: bytes, status: int) -> str:
    try:
        payload = json.loads(raw)
        message = payload.get("error") if isinstance(payload, dict) else None
    except (json.JSONDecodeError, UnicodeDecodeError):
        message = None
    if isinstance(message, str) and message.strip():
        return message.strip()[:300]
    return f"Autologin connector rejected the request with HTTP {status}"
