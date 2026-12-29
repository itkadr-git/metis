"""One Google owner proof for a proposed Gemini API project."""

from __future__ import annotations

import hmac
import re
import secrets
from base64 import urlsafe_b64encode
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any
from urllib.parse import urlencode, urlsplit

import aiohttp
import jwt

from app.core.auth.providers.oidc import (
    OidcMetadata,
    _signing_keys,
    hash_flow_value,
    identity_from_claims,
    verify_id_token,
)
from app.core.clients.oauth import generate_pkce_pair
from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.types import JsonValue
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.time import to_utc_naive
from app.modules.auth_providers.config import InvalidProviderConfigError, OidcProviderConfig, validate_https_url
from app.modules.model_sources.gemini_mapping import valid_gemini_project
from app.modules.model_sources.gemini_transport import _BEARER, _session
from app.modules.model_sources.gemini_wire import read_gemini_json

_ISSUER = "https://accounts.google.com"
_AUTHORIZE = f"{_ISSUER}/o/oauth2/v2/auth"
_TOKEN = "https://oauth2.googleapis.com/token"
_KEYS = "https://www.googleapis.com/oauth2/v3/certs"
_CALLBACK = "/api/provider-accounts/gemini/auth/callback"
_SCOPE = "openid email https://www.googleapis.com/auth/generative-language.retriever"
_EMAIL_SCOPE = "https://www.googleapis.com/auth/userinfo.email"
_ATTEMPT_SECONDS = 600
_MAX_PENDING = 8


class GeminiOwnerError(Exception):
    """Fixed reason for the caller; never carries a Google diagnostic."""


@dataclass(frozen=True, slots=True, repr=False)
class GeminiOwnerProof:
    subject: str
    email: str | None
    project: str
    access_token: str
    refresh_token: str
    expires_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class _Attempt:
    session_hash: str
    nonce_hash: str
    verifier: str
    project: str
    expected_subject: str | None
    created: int
    deadline: float


def _opaque(value: str, limit: int) -> bool:
    return 0 < len(value) <= limit and value.isascii() and value.isprintable() and " " not in value


def _configuration(client_id: str, secret: str, redirect: str) -> OidcProviderConfig:
    try:
        validate_https_url(redirect, field="redirect_uri", allow_query=False)
    except InvalidProviderConfigError:
        raise GeminiOwnerError("gemini_client_config_invalid") from None
    url = urlsplit(redirect)
    if (
        not re.fullmatch(r"[A-Za-z0-9-]{1,200}\.apps\.googleusercontent\.com", client_id)
        or not _opaque(secret, 1024)
        or not _opaque(redirect, 512)
        or not re.fullmatch(r"[A-Za-z0-9.-]+(:[0-9]{1,5})?", url.netloc)
        or url.port == 0
        or url.path != _CALLBACK
        or redirect != url.geturl()
    ):
        raise GeminiOwnerError("gemini_client_config_invalid")
    return OidcProviderConfig(_ISSUER, f"{_ISSUER}/.well-known/openid-configuration", client_id, secret, redirect)


async def _document(response: aiohttp.ClientResponse) -> dict[str, JsonValue]:
    if (
        response.status != 200
        or response.content_type != "application/json"
        or (response.charset or "utf-8").lower() != "utf-8"
        or response.headers.get("Content-Encoding", "identity").lower() != "identity"
    ):
        raise GeminiOwnerError("gemini_owner_exchange_failed")
    data = await read_gemini_json(response.content, max_bytes=256 * 1024)
    if "error" in data:
        raise GeminiOwnerError("gemini_owner_exchange_failed")
    return data


def _grant(data: dict[str, JsonValue]) -> tuple[str, str, str, int]:
    token, refresh, identity = data.get("access_token"), data.get("refresh_token"), data.get("id_token")
    duration, scopes = data.get("expires_in"), data.get("scope")
    if (
        data.get("token_type") != "Bearer"
        or not isinstance(token, str)
        or not _BEARER.fullmatch(token)
        or not isinstance(refresh, str)
        or not _opaque(refresh, 8192)
        or not isinstance(identity, str)
        or not _opaque(identity, 16384)
        or type(duration) is not int
        or not 0 < duration <= 86400
    ):
        raise GeminiOwnerError("gemini_owner_grant_invalid")
    if not isinstance(scopes, str):
        raise GeminiOwnerError("gemini_owner_scope_missing")
    granted = {"email" if scope == _EMAIL_SCOPE else scope for scope in scopes.split(" ")}
    requested = set(_SCOPE.split())
    if requested - granted:
        raise GeminiOwnerError("gemini_owner_scope_missing")
    if granted - requested:
        raise GeminiOwnerError("gemini_owner_scope_unexpected")
    return token, refresh, identity, duration


def _verify_owner(
    config: OidcProviderConfig, attempt: _Attempt, now: int, keys: dict[str, Any], identity: str, token: str
) -> tuple[str, str | None]:
    kid = jwt.get_unverified_header(identity).get("kid")
    candidates = [key for key in _signing_keys(keys) if key.get("kid") == kid]
    if not isinstance(kid, str) or not kid or len(candidates) != 1:
        raise GeminiOwnerError("gemini_owner_key_invalid")
    metadata = OidcMetadata(_ISSUER, _AUTHORIZE, _TOKEN, _KEYS, ("RS256",), "client_secret_post", tuple(candidates))
    claims = verify_id_token(
        identity,
        config=config,
        metadata=metadata,
        key=candidates[0],
        nonce_hash=attempt.nonce_hash,
        flow_created_at=attempt.created,
        now=now,
    )
    expected_hash = urlsafe_b64encode(sha256(token.encode("ascii")).digest()[:16]).rstrip(b"=").decode("ascii")
    binding = claims.get("at_hash")
    owner = identity_from_claims(claims, config)
    if (
        owner is None
        or not _opaque(owner.subject, 255)
        or claims.get("azp", config.client_id) != config.client_id
        or type(claims["exp"]) is not int
        or claims["exp"] <= now
        or not isinstance(binding, str)
        or not binding.isascii()
        or not hmac.compare_digest(binding, expected_hash)
    ):
        raise GeminiOwnerError("gemini_owner_identity_invalid")
    if attempt.expected_subject is not None and owner.subject != attempt.expected_subject:
        raise GeminiOwnerError("gemini_owner_mismatch")
    return owner.subject, owner.email if "email_verified" in claims else None


class GeminiOwnerFlow:
    """Held by one application worker; callers supply an authenticated session binding."""

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        clock: Clock = REAL_CLOCK,
        scheduler: Scheduler = REAL_SCHEDULER,
    ) -> None:
        self._config = _configuration(client_id, client_secret, redirect_uri)
        self._clock = clock
        self._scheduler = scheduler
        self._pending: dict[str, _Attempt] = {}

    @property
    def callback_uri(self) -> str:
        return self._config.redirect_uri

    def discard(self, *, session_binding: str, state: str) -> None:
        key = hash_flow_value(state)
        attempt = self._pending.get(key)
        if attempt is not None and hmac.compare_digest(attempt.session_hash, hash_flow_value(session_binding)):
            del self._pending[key]

    def begin(self, *, session_binding: str, project: str, expected_subject: str | None = None) -> str:
        if not valid_gemini_project(project):
            raise GeminiOwnerError("gemini_project_required")
        if not _opaque(session_binding, 4096) or (expected_subject is not None and not _opaque(expected_subject, 255)):
            raise GeminiOwnerError("gemini_owner_attempt_invalid")
        now = self._clock.monotonic()
        self._pending = {key: value for key, value in self._pending.items() if value.deadline > now}
        if len(self._pending) >= _MAX_PENDING:
            raise GeminiOwnerError("gemini_owner_busy")
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        verifier, challenge = generate_pkce_pair()
        self._pending[hash_flow_value(state)] = _Attempt(
            hash_flow_value(session_binding),
            hash_flow_value(nonce),
            verifier,
            project,
            expected_subject,
            int(self._clock.time()),
            now + _ATTEMPT_SECONDS,
        )
        return (
            _AUTHORIZE
            + "?"
            + urlencode(
                {
                    "client_id": self._config.client_id,
                    "redirect_uri": self._config.redirect_uri,
                    "response_type": "code",
                    "scope": _SCOPE,
                    "access_type": "offline",
                    "prompt": "select_account consent",
                    "state": state,
                    "nonce": nonce,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                }
            )
        )

    async def complete(
        self,
        *,
        session_binding: str,
        state: str,
        code: str | None,
        route: ResolvedUpstreamRoute | None,
        allow_direct_egress: bool = False,
        error: str | None = None,
        verify_access: Callable[[], Awaitable[None]] | None = None,
    ) -> GeminiOwnerProof:
        if not _opaque(state, 128) or not _opaque(session_binding, 4096):
            raise GeminiOwnerError("gemini_owner_attempt_invalid")
        key = hash_flow_value(state)
        attempt = self._pending.get(key)
        if attempt is None or not hmac.compare_digest(attempt.session_hash, hash_flow_value(session_binding)):
            raise GeminiOwnerError("gemini_owner_attempt_invalid")
        del self._pending[key]
        remaining = attempt.deadline - self._clock.monotonic()
        if remaining <= 0:
            raise GeminiOwnerError("gemini_owner_attempt_expired")
        if error is not None or not code or not _opaque(code, 8192):
            raise GeminiOwnerError("gemini_owner_denied")
        if route is None and allow_direct_egress is not True:
            raise GeminiOwnerError("gemini_owner_route_required")
        form = {
            "code": code,
            "client_id": self._config.client_id,
            "client_secret": self._config.client_secret,
            "redirect_uri": self._config.redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": attempt.verifier,
        }
        start = to_utc_naive(self._clock.now())
        try:
            async with self._scheduler.timeout(min(remaining, 20.0)):
                if verify_access is not None:
                    await verify_access()
                session, proxy = _session(route, allow_direct_egress)
                async with session:
                    async with session.post(_TOKEN, data=form, allow_redirects=False, **proxy) as response:
                        token, refresh, identity, duration = _grant(await _document(response))
                    if verify_access is not None:
                        await verify_access()
                    async with session.get(_KEYS, allow_redirects=False, **proxy) as response:
                        keys = await _document(response)
                subject, email = _verify_owner(self._config, attempt, int(self._clock.time()), keys, identity, token)
        except GeminiOwnerError:
            raise
        except TimeoutError:
            raise GeminiOwnerError("gemini_owner_timeout") from None
        except Exception:
            raise GeminiOwnerError("gemini_owner_verification_failed") from None
        expires_at = start + timedelta(seconds=duration)
        if self._clock.monotonic() >= attempt.deadline or to_utc_naive(self._clock.now()) >= expires_at:
            raise GeminiOwnerError("gemini_owner_attempt_expired")
        return GeminiOwnerProof(subject, email, attempt.project, token, refresh, expires_at)
