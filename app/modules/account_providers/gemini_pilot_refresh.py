"""Manual metadata checks for an existing Gemini pilot enrollment."""

from __future__ import annotations

import asyncio
import hmac
import json
import secrets
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import TokenEncryptor
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.time import utcnow
from app.db.models import ProviderAccount, ProviderAccountModelSync
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.gemini_auth import GeminiOwnerError
from app.modules.account_providers.gemini_enrollment import GeminiEnrollmentError, catalog_failure
from app.modules.account_providers.onboarding import is_gemini_enrollment_key
from app.modules.account_providers.serving import ProviderServingPool, ServingOwner
from app.modules.account_providers.states import ProviderAccountState
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_catalog import sync_gemini_catalog
from app.modules.model_sources.gemini_transport import GEMINI_ACCESS_CHANGED, gemini_error

if TYPE_CHECKING:
    from app.modules.account_providers.gemini_pilot import GeminiProject, Operator

_CHANGED = "gemini_refresh_changed"


class GeminiPilotRefresh:
    def __init__(
        self,
        policy: Callable[[Operator], tuple[GeminiProject, ...]],
        permitted: Callable[[Operator, str | None, GeminiProject], set[str]],
        current_route: Callable[[AsyncSession], Awaitable[ResolvedUpstreamRoute | None]],
        direct: bool,
    ) -> None:
        self._policy = policy
        self._permitted = permitted
        self._route = current_route
        self._direct = direct
        self._key = secrets.token_bytes(32)
        self._pool: ProviderServingPool | None = None
        self._pending: set[str] = set()
        self._closed = False

    def close(self) -> None:
        self._closed = True

    def reference(
        self,
        actor: Operator,
        row: ProviderAccount,
        choice: GeminiProject,
        allowed: set[str],
        sync: ProviderAccountModelSync | None,
    ) -> str | None:
        if (
            self._closed
            or not allowed
            or not row.identity_subject
            or row.state != ProviderAccountState.ACTIVE.value
            or row.access_expires_at is None
            or row.access_expires_at <= utcnow()
            or (sync is not None and sync.status == "reauth_required" and sync.attempted_at >= row.last_refresh)
        ):
            return None
        selection = [
            actor.binding,
            row.account_key,
            row.identity_subject,
            row.last_refresh.isoformat(),
            row.access_expires_at.isoformat(),
            choice.project,
            choice.label,
            choice.billing,
            sorted(allowed),
            sync.attempt_id if sync else None,
            sync.status if sync else None,
        ]
        tag = hmac.new(self._key, json.dumps(selection).encode(), "sha256")
        tag.update(row.access_token_encrypted)
        return tag.hexdigest()

    async def check(self, actor: Operator, account_key: str, ref: str) -> int:
        if self._closed or not is_gemini_enrollment_key(account_key):
            raise GeminiEnrollmentError(_CHANGED)
        if account_key in self._pending or len(self._pending) >= 8:
            raise GeminiEnrollmentError("gemini_catalog_busy")
        self._pending.add(account_key)
        try:
            async with asyncio.timeout(90):
                return await self._refresh(actor, account_key, ref)
        except GeminiOwnerError:
            raise GeminiEnrollmentError("gemini_owner_route_required") from None
        except TimeoutError:
            raise GeminiEnrollmentError("model_source_timeout") from None
        except (SQLAlchemyError, OSError, ValueError):
            raise GeminiEnrollmentError("gemini_catalog_unavailable") from None
        finally:
            self._pending.discard(account_key)

    async def _refresh(self, actor: Operator, account_key: str, ref: str) -> int:
        identity = (ProviderKey.GEMINI.value, account_key)
        async with SessionLocal() as db:
            account = await db.get(ProviderAccount, identity)
            if account is None:
                raise GeminiEnrollmentError(_CHANGED)
            choice = next((p for p in self._policy(actor) if p.project == account.provider_project_id), None)
            if choice is None:
                raise GeminiEnrollmentError(_CHANGED)
            allowed = self._permitted(actor, account.identity_subject, choice)
            sync = await db.get(ProviderAccountModelSync, identity)
            expected = self.reference(actor, account, choice, allowed, sync)
            if not expected or not secrets.compare_digest(expected, ref):
                raise GeminiEnrollmentError(_CHANGED)
            owner = ServingOwner.from_grant(
                *identity,
                account.last_refresh,
                account.access_token_encrypted,
                account.provider_project_id,
                identity_subject=account.identity_subject,
            )
            expiry = account.access_expires_at
            route = await self._route(db)

        async def verify(session: AsyncSession, *, publishing: bool = False) -> None:
            await actor.verify(session, lock=publishing)
            if await self._route(session) != route:
                raise GeminiEnrollmentError("gemini_owner_route_required")
            current = await session.get(ProviderAccount, identity, populate_existing=True)
            if (
                self._closed
                or current is None
                or expiry is None
                or expiry <= utcnow()
                or current.access_expires_at != expiry
                or (not publishing and current.state != ProviderAccountState.ACTIVE.value)
                or not owner.matches(
                    *identity,
                    current.last_refresh,
                    current.access_token_encrypted,
                    current.provider_project_id,
                    identity_subject=current.identity_subject,
                )
                or choice not in self._policy(actor)
                or self._permitted(actor, owner.identity_subject, choice) != allowed
            ):
                raise GeminiEnrollmentError(_CHANGED)

        denied: GeminiEnrollmentError | None = None

        async def approved(candidate: ServingOwner) -> str | None:
            nonlocal denied
            if candidate != owner or denied is not None:
                return None
            try:
                async with SessionLocal() as session:
                    await verify(session)
            except GeminiOwnerError:
                denied = GeminiEnrollmentError("gemini_owner_route_required")
            except GeminiEnrollmentError as exc:
                denied = exc
            return choice.project if denied is None else None

        async def publish(session: AsyncSession) -> None:
            nonlocal denied
            try:
                await verify(session, publishing=True)
            except (GeminiOwnerError, GeminiEnrollmentError) as exc:
                denied = GeminiEnrollmentError(str(exc))
                raise gemini_error(GEMINI_ACCESS_CHANGED) from None

        if self._pool is None:
            self._pool = ProviderServingPool(SessionLocal, TokenEncryptor())
        try:
            models = await sync_gemini_catalog(
                owner,
                pool=self._pool,
                session_factory=SessionLocal,
                resolve_approved_project=approved,
                route=route,
                allow_direct_egress=self._direct,
                verify_publication=publish,
            )
        except ModelSourceForwardingError as exc:
            if denied is not None:
                raise denied from None
            raise catalog_failure(exc) from None
        return len(allowed.intersection(models))
