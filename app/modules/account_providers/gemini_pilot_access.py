"""One-worker, one-model discovery permissions for the private Gemini pilot."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timezone
from typing import TYPE_CHECKING

from sqlalchemy.exc import SQLAlchemyError

from app.core.exceptions import DashboardConflictError, ProxyAuthError, ProxyUpstreamError
from app.db.models import ModelSource, ProviderAccount
from app.db.session import SessionLocal
from app.modules.account_providers.catalog_repository import model_observations
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.gemini_enrollment import GeminiEnrollmentError
from app.modules.account_providers.onboarding import is_gemini_enrollment_key
from app.modules.account_providers.serving import ServingOwner
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeyData, ApiKeyInvalidError, ApiKeysService
from app.modules.model_sources.gemini_mapping import GEMINI_PREFIX, gemini_source_id, valid_gemini_name
from app.modules.model_sources.gemini_pricing import gemini_text_priced
from app.modules.model_sources.gemini_source import gemini_setup_state
from app.modules.model_sources.gemini_tools import GeminiToolScope
from app.modules.model_sources.selection import allowed_source_ids_for_api_key

if TYPE_CHECKING:
    from app.modules.account_providers.gemini_pilot import GeminiProject, Operator

PREVIEW_SECONDS = 300
ACCESS_SECONDS = 900
_MAX_SLOTS = 64


@dataclass(frozen=True, slots=True, repr=False)
class CatalogTarget:
    key_id: str
    account_key: str
    model: str


@dataclass(frozen=True, slots=True, repr=False)
class CatalogDecision:
    target: CatalogTarget
    owner: ServingOwner
    choice: GeminiProject
    key_generation: bytes
    mapping_id: int
    created: int


@dataclass(slots=True, repr=False)
class _Slot:
    actor: Operator
    deadline: float
    decision: CatalogDecision | None = None
    ref: str | None = None
    granted: bool = False


def _denied() -> DashboardConflictError:
    return DashboardConflictError("Review the pilot key and model access.", code="gemini_catalog_access_unavailable")


class GeminiPilotCatalog:
    def __init__(self, choice_for: Callable[[Operator, ServingOwner, str], GeminiProject | None]) -> None:
        self._choice_for = choice_for
        self._slots: dict[str, _Slot] = {}
        self._closed = False

    def close(self) -> None:
        self._closed = True
        self._slots.clear()

    def _current(self, key_id: str, slot: _Slot) -> bool:
        return self._slots.get(key_id) is slot and slot.deadline > asyncio.get_running_loop().time()

    def _discard(self, key_id: str, slot: _Slot) -> None:
        if self._slots.get(key_id) is slot:
            del self._slots[key_id]

    async def _review(
        self, actor: Operator, target: CatalogTarget, *, bearer: str | None = None
    ) -> CatalogDecision | None:
        if not is_gemini_enrollment_key(target.account_key) or not valid_gemini_name(target.model):
            return None
        native = target.model.removeprefix(GEMINI_PREFIX)
        async with asyncio.timeout(10), SessionLocal() as db:
            account = await db.get(ProviderAccount, (ProviderKey.GEMINI.value, target.account_key))
            if account is None:
                return None
            owner = ServingOwner.from_grant(
                account.provider_key,
                account.account_key,
                account.last_refresh,
                account.access_token_encrypted,
                account.provider_project_id,
                identity_subject=account.identity_subject,
            )
            choice = self._choice_for(actor, owner, native)
            if choice is None:
                return None
            source_id = gemini_source_id(choice.project)
            source = await db.get(ModelSource, source_id)
            if source is None:
                return None
            syncs, inventories = await model_observations(db, ProviderKey.GEMINI, [target.account_key])
            await db.refresh(account)
            await db.refresh(source)
            await db.refresh(source, ["models"])
            syncs, inventories = await model_observations(db, ProviderKey.GEMINI, [target.account_key])
            if not owner.matches(
                account.provider_key,
                account.account_key,
                account.last_refresh,
                account.access_token_encrypted,
                account.provider_project_id,
                identity_subject=account.identity_subject,
            ):
                return None
            status, public = gemini_setup_state(
                account,
                choice.project,
                source,
                syncs.get(target.account_key),
                inventories.get(target.account_key, set()),
                {native},
            )
            if status != "configured" or public != [target.model]:
                return None
            mapping = next(row for row in source.models if row.model == target.model)
            key, generation = await ApiKeysService(ApiKeysRepository(db)).review_access(target.key_id, bearer=bearer)
            sources = allowed_source_ids_for_api_key(key)
            if sources is not None and source_id not in sources:
                return None
            if not GeminiToolScope.permits_model(key, owner, target.model):
                return None
            if key.has_cost_limit_for(target.model) and not gemini_text_priced(mapping):
                return None
            await actor.verify(db)
            decision = CatalogDecision(
                target,
                owner,
                choice,
                generation,
                mapping.id,
                int(mapping.created_at.replace(tzinfo=timezone.utc).timestamp()),
            )
        if self._choice_for(actor, owner, native) != choice:
            return None
        return decision

    async def _admin_review(self, actor: Operator, target: CatalogTarget) -> CatalogDecision:
        try:
            decision = await self._review(actor, target)
        except (ApiKeyInvalidError, GeminiEnrollmentError, SQLAlchemyError, TimeoutError, ValueError, RecursionError):
            raise _denied() from None
        if decision is None:
            raise _denied()
        return decision

    async def preview(self, actor: Operator, target: CatalogTarget) -> tuple[str, CatalogDecision]:
        now = asyncio.get_running_loop().time()
        self._slots = {key: item for key, item in self._slots.items() if item.deadline > now}
        key_id = target.key_id
        existing = self._slots.get(key_id)
        if self._closed or (existing is None and len(self._slots) >= _MAX_SLOTS):
            raise _denied()
        if existing and (existing.granted or existing.actor != actor or not existing.ref):
            raise _denied()
        slot = _Slot(actor, now + PREVIEW_SECONDS)
        self._slots[key_id] = slot
        try:
            decision = await self._admin_review(actor, target)
            if not self._current(key_id, slot):
                raise _denied()
            slot.decision = decision
            slot.ref = secrets.token_urlsafe(32)
            return slot.ref, decision
        finally:
            if slot.ref is None:
                self._discard(key_id, slot)

    async def confirm(self, actor: Operator, ref: str) -> CatalogDecision:
        for key_id, slot in self._slots.items():
            if slot.actor == actor and slot.ref and secrets.compare_digest(slot.ref, ref):
                break
        else:
            raise _denied()
        slot.ref = None
        try:
            if not self._current(key_id, slot) or slot.decision is None:
                raise _denied()
            decision = await self._admin_review(actor, slot.decision.target)
            if decision != slot.decision or not self._current(key_id, slot):
                raise _denied()
            slot.granted = True
            slot.deadline = asyncio.get_running_loop().time() + ACCESS_SECONDS
            return decision
        finally:
            if not slot.granted:
                self._discard(key_id, slot)

    def revoke(self, actor: Operator, key_id: str) -> bool:
        slot = self._slots.get(key_id)
        if slot is None or slot.actor.user_id != actor.user_id:
            raise _denied()
        active = slot.granted and self._current(key_id, slot)
        self._discard(key_id, slot)
        return active

    async def authenticate(self, bearer: str) -> ApiKeyData:
        try:
            async with asyncio.timeout(10), SessionLocal() as db:
                key, _ = await ApiKeysService(ApiKeysRepository(db)).review_bearer(bearer)
                return key
        except ApiKeyInvalidError:
            raise ProxyAuthError("Invalid API key") from None
        except (SQLAlchemyError, TimeoutError):
            raise ProxyUpstreamError("Gemini catalog is unavailable.") from None

    async def discover(self, key_id: str, bearer: str) -> CatalogDecision | None:
        slot = self._slots.get(key_id)
        if slot is None or not slot.granted or slot.decision is None or not self._current(key_id, slot):
            return None
        try:
            current = await self._review(slot.actor, slot.decision.target, bearer=bearer)
        except ApiKeyInvalidError:
            raise ProxyAuthError("Invalid API key") from None
        except GeminiEnrollmentError:
            current = None
        except (SQLAlchemyError, TimeoutError, ValueError, RecursionError):
            raise ProxyUpstreamError("Gemini catalog is unavailable.") from None
        if current != slot.decision or not self._current(key_id, slot):
            self._discard(key_id, slot)
            return None
        return current
