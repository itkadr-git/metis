from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

import aiohttp
from yarl import URL

from app.core.clients.xai_oauth import (
    XAI_OAUTH_CLIENT_ID,
    XAI_OAUTH_SCOPE,
    XaiDeviceCode,
    XaiDevicePending,
    XaiOAuthError,
    XaiTokens,
    extract_xai_account_claims,
    poll_xai_device_token,
    request_xai_device_code,
)
from app.core.crypto import TokenEncryptor
from app.db.session import get_background_session
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.onboarding import ProviderAccountImport, ProviderAccountOnboardingService
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.autologin.local.driver import AttemptFailed
from app.modules.autologin.local.grok_worker import (
    GROK_PROVIDER_KEY,
    ServiceFactory,
    onboard_local_grok,
    open_grok_onboarding_service,
)
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore

_ACCOUNTS_URL = "https://accounts.x.ai"
_AUTH_URL = "https://auth.x.ai"
_ALLOWED_HOSTS = {"accounts.x.ai", "auth.x.ai"}
_BUILD_SCOPE = XAI_OAUTH_SCOPE + " conversations:read conversations:write"
_TURNSTILE_SITEKEY = "0x4AAAAAAAhr9JGVDZbrZOo0"
_SOLVER_TIMEOUT_SECONDS = 90.0
_SOLVER_POLL_SECONDS = 5.0


class GrokPasswordLoginError(Exception):
    def __init__(self, code: str, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.permanent = permanent


class GrokPasswordFallbackError(GrokPasswordLoginError):
    pass


class _ConsentParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.token = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "input":
            return
        values = dict(attrs)
        if values.get("name") == "consent_token" and (values.get("type") or "").lower() == "hidden":
            self.token = values.get("value") or ""


class YesCaptchaSolver:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        key: str,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._session = session
        self._key = key
        self._sleep = sleep
        self._clock = clock

    async def solve(self) -> str:
        created = await self._call(
            "https://api.yescaptcha.com/createTask",
            {
                "clientKey": self._key,
                "task": {
                    "type": "TurnstileTaskProxyless",
                    "websiteURL": _ACCOUNTS_URL,
                    "websiteKey": _TURNSTILE_SITEKEY,
                },
            },
        )
        if created.get("errorId") != 0 or not isinstance(created.get("taskId"), str) or not created["taskId"]:
            raise GrokPasswordFallbackError("captcha", "YesCaptcha task could not be created")
        task_id = created["taskId"]
        deadline = self._clock() + _SOLVER_TIMEOUT_SECONDS
        while self._clock() < deadline:
            await self._sleep(_SOLVER_POLL_SECONDS)
            result = await self._call(
                "https://api.yescaptcha.com/getTaskResult",
                {"clientKey": self._key, "taskId": task_id},
            )
            if result.get("errorId") != 0:
                raise GrokPasswordFallbackError("captcha", "YesCaptcha task failed")
            solution = result.get("solution")
            token = solution.get("token") if isinstance(solution, dict) else None
            if result.get("status") == "ready" and isinstance(token, str) and token.strip():
                return token
        raise GrokPasswordFallbackError("captcha_timeout", "YesCaptcha solve timed out")

    async def _call(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            async with self._session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=20)) as response:
                data = await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            raise GrokPasswordFallbackError("captcha", "YesCaptcha request failed") from None
        if not isinstance(data, dict):
            raise GrokPasswordFallbackError("captcha", "YesCaptcha returned an invalid response")
        return data


class GrokPasswordClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        key: str,
        *,
        solver: Any = None,
        device_code: Callable[..., Awaitable[XaiDeviceCode]] = request_xai_device_code,
        token_poll: Callable[..., Awaitable[XaiTokens | XaiDevicePending]] = poll_xai_device_token,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._session = session
        self._solver = solver or YesCaptchaSolver(session, key, sleep=sleep)
        self._device_code = device_code
        self._token_poll = token_poll
        self._sleep = sleep

    async def authorize(self, email: str, password: str) -> XaiTokens:
        turnstile = await self._solver.solve()
        sso = await self._password_sso(email, password, turnstile)
        self._seed_sso(sso)
        await self._validate_sso()
        device = await self._device_code(
            client_id=XAI_OAUTH_CLIENT_ID,
            scope=_BUILD_SCOPE,
            session=self._session,
            timeout_seconds=30,
            allow_direct_egress=True,
        )
        await self._approve(device)
        return await self._poll(device)

    async def _password_sso(self, email: str, password: str, turnstile: str) -> str:
        payload = {
            "rpc": "createSession",
            "req": {
                "createSessionRequest": {
                    "credentials": {
                        "case": "emailAndPassword",
                        "value": {"email": email, "clearTextPassword": password},
                    }
                },
                "turnstileToken": turnstile,
            },
        }
        status, _, data, _ = await self._request(
            "POST",
            _ACCOUNTS_URL + "/api/rpc",
            json_body=payload,
            headers={"Origin": _ACCOUNTS_URL, "Referer": _ACCOUNTS_URL + "/sign-in?redirect=grok-com&email=true"},
        )
        document = self._json_object(data)
        error = document.get("error")
        if status in {401, 403} or (
            isinstance(error, str) and error.lower() in {"invalid credentials", "incorrect password", "wrong password"}
        ):
            raise GrokPasswordLoginError("bad_password", "xAI отклонил email или пароль", permanent=True)
        if status != 200 or error:
            raise GrokPasswordFallbackError("password_login", "xAI password login is unavailable")
        setter = document.get("cookieSetterUrl")
        if not isinstance(setter, str) or not setter:
            raise GrokPasswordFallbackError("password_login", "xAI password login returned no cookie setter")
        status, _, _, headers = await self._request("GET", self._safe_url(setter))
        for cookie in headers.getall("Set-Cookie", ()):
            if cookie.startswith("sso="):
                token = cookie[4:].split(";", 1)[0].strip()
                if token:
                    return token
        raise GrokPasswordFallbackError("password_login", f"xAI returned no SSO cookie (status={status})")

    def _seed_sso(self, token: str) -> None:
        self._session.cookie_jar.update_cookies({"sso": token}, URL(_ACCOUNTS_URL + "/"))
        self._session.cookie_jar.update_cookies({"sso": token}, URL(_AUTH_URL + "/"))

    async def _validate_sso(self) -> None:
        status, final_url, _, _ = await self._request("GET", _ACCOUNTS_URL + "/")
        if status == 401 or "sign-in" in final_url or "sign-up" in final_url:
            raise GrokPasswordFallbackError("sso_unauthorized", "Grok SSO cookie was rejected")
        if not 200 <= status < 400:
            raise GrokPasswordFallbackError("sso_unauthorized", "Grok SSO validation failed")

    async def _approve(self, device: XaiDeviceCode) -> None:
        verification = device.verification_url_complete or device.verification_url
        await self._request("GET", self._safe_url(verification))
        status, final_url, body, _ = await self._request(
            "POST", _AUTH_URL + "/oauth2/device/verify", data={"user_code": device.user_code}
        )
        if not 200 <= status < 400 or "consent" not in final_url:
            raise GrokPasswordFallbackError("device_verify", "xAI device verification did not reach consent")
        parser = _ConsentParser()
        parser.feed(body)
        approval = {
            "user_code": device.user_code,
            "action": "allow",
            "principal_type": "User",
            "principal_id": "",
        }
        if parser.token:
            approval["consent_token"] = parser.token
        status, final_url, _, _ = await self._request(
            "POST",
            _AUTH_URL + "/oauth2/device/approve",
            data=approval,
            headers={"Origin": _AUTH_URL, "Referer": final_url},
        )
        if not 200 <= status < 400 or "done" not in final_url:
            raise GrokPasswordFallbackError("device_approve", "xAI device approval did not complete")

    async def _poll(self, device: XaiDeviceCode) -> XaiTokens:
        deadline = time.monotonic() + min(device.expires_in_seconds, 90)
        interval = max(1, device.interval_seconds)
        while time.monotonic() < deadline:
            await self._sleep(interval)
            try:
                result = await self._token_poll(
                    device_code=device.device_code,
                    session=self._session,
                    timeout_seconds=30,
                    allow_direct_egress=True,
                )
            except XaiOAuthError as exc:
                raise GrokPasswordFallbackError(exc.code, exc.message) from None
            if isinstance(result, XaiDevicePending):
                if result.slow_down:
                    interval += 5
                continue
            if result.access_token and result.refresh_token:
                return result
            raise GrokPasswordFallbackError("token_incomplete", "xAI token response is incomplete")
        raise GrokPasswordFallbackError("token_timeout", "xAI token polling timed out")

    async def _request(
        self,
        method: str,
        url: str,
        *,
        data: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str, str, Any]:
        current_method = method
        current_url = self._safe_url(url)
        current_data = data
        for _ in range(9):
            try:
                async with self._session.request(
                    current_method,
                    current_url,
                    data=current_data,
                    json=json_body,
                    headers=headers,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as response:
                    body = await response.text()
                    status = response.status
                    response_headers = response.headers
                    location = response_headers.get("Location")
            except (aiohttp.ClientError, asyncio.TimeoutError):
                raise GrokPasswordFallbackError("transport", "xAI request failed") from None
            if status not in {301, 302, 303, 307, 308} or not location:
                return status, current_url, body, response_headers
            current_url = self._safe_url(urljoin(current_url, location))
            if status in {301, 302, 303}:
                current_method = "GET"
                current_data = None
                json_body = None
        raise GrokPasswordFallbackError("redirects", "xAI returned too many redirects")

    @staticmethod
    def _safe_url(url: str) -> str:
        parsed = urlparse(url)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in _ALLOWED_HOSTS
            or parsed.username
            or parsed.password
            or parsed.port is not None
            or parsed.fragment
        ):
            raise GrokPasswordFallbackError("url", "xAI returned an untrusted URL")
        return url

    @staticmethod
    def _json_object(body: str) -> dict[str, Any]:
        try:
            value = json.loads(body)
        except ValueError:
            raise GrokPasswordFallbackError("json", "xAI returned invalid JSON") from None
        if not isinstance(value, dict):
            raise GrokPasswordFallbackError("json", "xAI returned an invalid response")
        return value


class GrokPasswordFirstWorker:
    def __init__(
        self,
        store: LocalAutologinStore,
        n: int,
        attempt_id: str,
        fallback: Any,
        *,
        client_factory: Callable[[str], Any] | None = None,
        service_factory: ServiceFactory = open_grok_onboarding_service,
    ) -> None:
        self._store = store
        self._n = n
        self._attempt_id = attempt_id
        self._fallback = fallback
        self._client_factory = client_factory
        self._service_factory = service_factory

    async def run(self) -> None:
        if await self.run_direct():
            return
        await self.run_browser()

    async def run_browser(self) -> None:
        await self._fallback.run()

    async def run_direct(self) -> bool:
        key = self._store.yescaptcha_key()
        if not key:
            return False
        credentials = self._store.load_credentials(self._n)
        try:
            if self._client_factory:
                tokens = await self._client_factory(key).authorize(
                    str(credentials["email"]), str(credentials["password"])
                )
            else:
                async with aiohttp.ClientSession() as session:
                    tokens = await GrokPasswordClient(session, key).authorize(
                        str(credentials["email"]), str(credentials["password"])
                    )
            if self._store.current_attempt() != {"n": self._n, "attempt_id": self._attempt_id}:
                raise LocalAutologinConflictError("Autologin attempt is no longer owned")
            summary = await self._persist(tokens)
        except GrokPasswordFallbackError:
            return False
        except GrokPasswordLoginError as exc:
            raise AttemptFailed(exc.code, str(exc), permanent=exc.permanent) from None
        if self._store.current_attempt() != {"n": self._n, "attempt_id": self._attempt_id}:
            raise LocalAutologinConflictError("Autologin attempt is no longer owned")
        await self._sync_catalog(str(json.loads(summary)["account_key"]))
        await onboard_local_grok(self._store, self._n, summary)
        if not self._store.finish_attempt(self._n, self._attempt_id, status="done"):
            raise LocalAutologinConflictError("Autologin attempt is no longer owned")
        return True

    async def _sync_catalog(self, account_key: str) -> None:
        try:
            async with self._service_factory() as service:
                await service.sync_catalog(account_key)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Grok catalog setup failed after password onboarding exception_type=%s",
                type(exc).__name__,
            )

    async def _persist(self, tokens: XaiTokens) -> bytes:
        access_claims = extract_xai_account_claims(tokens.access_token)
        claims = extract_xai_account_claims(tokens.id_token or "")
        subject = claims.subject or access_claims.subject
        if not subject:
            raise GrokPasswordLoginError("grok_error", "xAI не вернул идентификатор учётной записи")
        async with get_background_session() as session:
            repository = ProviderAccountRepository(session, TokenEncryptor())
            onboarded = await ProviderAccountOnboardingService(repository).onboard_account(
                ProviderAccountImport(
                    provider_key=ProviderKey.GROK,
                    account_key=subject,
                    access_token=tokens.access_token,
                    access_expires_at=tokens.expires_at or access_claims.expires_at,
                    refresh_token=tokens.refresh_token,
                    id_token=tokens.id_token,
                    email=claims.email or access_claims.email,
                    display_name=claims.name or access_claims.name,
                    identity_subject=subject,
                )
            )
        if self._store.current_attempt() != {"n": self._n, "attempt_id": self._attempt_id}:
            raise LocalAutologinConflictError("Autologin attempt is no longer owned")
        return json.dumps(
            {"provider": GROK_PROVIDER_KEY, "account_key": subject, "account_created": onboarded.created},
            ensure_ascii=False,
        ).encode("utf-8")
