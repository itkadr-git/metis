"""Worker-local Gemini API enrollment and separate source preparation for the dashboard pilot."""

from __future__ import annotations

import asyncio
import re
import secrets
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from time import time
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import shutdown
from app.core.auth.dashboard_access import PRESET_ROLE_IDS, DashboardPrincipal, Permission, PresetRoleSlug
from app.core.auth.dashboard_mode import DashboardAuthMode
from app.core.crypto import TokenEncryptor
from app.core.exceptions import DashboardConflictError, DashboardNotFoundError, DashboardPermissionError
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.time import to_utc_naive
from app.db.models import DashboardUser, DashboardUserStatus, ModelSource, ProviderAccount
from app.db.session import SessionLocal
from app.modules.account_providers.catalog_repository import model_observations
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.gemini_auth import GeminiOwnerError, GeminiOwnerFlow
from app.modules.account_providers.gemini_enrollment import (
    GeminiCatalogApproval,
    GeminiEnrollment,
    GeminiEnrollmentError,
    GeminiRenewal,
    enroll_gemini,
)
from app.modules.account_providers.gemini_pilot_access import GeminiPilotCatalog
from app.modules.account_providers.gemini_pilot_refresh import GeminiPilotRefresh
from app.modules.account_providers.onboarding import is_gemini_enrollment_key
from app.modules.account_providers.schemas import GeminiSourceSetup
from app.modules.account_providers.serving import ServingOwner
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE, get_dashboard_session_store
from app.modules.model_sources.forwarding import ModelSourceForwardingError
from app.modules.model_sources.gemini_mapping import (
    GEMINI_PREFIX,
    gemini_source_id,
    valid_gemini_project,
    valid_gemini_slug,
)
from app.modules.model_sources.gemini_source import GeminiProjectSource, gemini_setup_state


@dataclass(frozen=True, slots=True, repr=False)
class GeminiProject:
    project: str
    label: str
    billing: Literal["free_tier", "paid_api"]
    models: tuple[str, ...]

    def __post_init__(self) -> None:
        if (
            not valid_gemini_project(self.project)
            or not re.fullmatch(r"[\w .()-]{1,64}", self.label)
            or not self.label.strip()
            or self.label.strip() != self.label
            or self.billing not in ("free_tier", "paid_api")
            or not isinstance(self.models, tuple)
            or not 1 <= len(self.models) <= 100
            or len(set(self.models)) != len(self.models)
            or not all(valid_gemini_slug(model) for model in self.models)
        ):
            raise ValueError("Invalid Gemini project policy")


@dataclass(frozen=True, slots=True, repr=False)
class Operator:
    user_id: str
    binding: str
    generation: int
    expires_at: int

    async def verify(self, session: AsyncSession, *, lock: bool = False) -> None:
        user = await session.get(DashboardUser, self.user_id, with_for_update=lock, populate_existing=True)
        if (
            user is None
            or user.status != DashboardUserStatus.ACTIVE.value
            or user.must_change_password
            or user.role_id != PRESET_ROLE_IDS[PresetRoleSlug.ADMIN]
            or user.session_generation != self.generation
            or self.expires_at <= time()
        ):
            raise GeminiEnrollmentError("gemini_session_changed")

    async def verify_for_sign_in(self, session: AsyncSession) -> None:
        try:
            await self.verify(session)
        except GeminiEnrollmentError:
            raise GeminiOwnerError("gemini_session_changed") from None


@dataclass(slots=True, repr=False)
class _SourceOffer:
    operator: Operator
    flow_id: str
    owner: ServingOwner
    choice: GeminiProject
    model: str
    expiry: asyncio.TimerHandle
    ref: str | None = None
    processing: bool = False

    @property
    def public_model(self) -> str:
        return GEMINI_PREFIX + self.model


@dataclass(frozen=True, slots=True, repr=False)
class _Selection:
    deadline: float
    projects: dict[str, GeminiProject]
    renewal: GeminiRenewal | None


@dataclass(slots=True, repr=False)
class _Login:
    operator: Operator
    choice: GeminiProject
    model: str
    state: str
    expiry: asyncio.TimerHandle
    route: ResolvedUpstreamRoute | None
    renewal: GeminiRenewal | None
    code: str | None = None
    denied: bool = False
    processing: bool = False


def _expired_offer() -> DashboardNotFoundError:
    return DashboardNotFoundError("Review the saved Gemini account.", code="gemini_source_offer_expired")


def _unknown() -> DashboardNotFoundError:
    return DashboardNotFoundError("Start a new Gemini sign-in.", code="gemini_flow_expired")


def _changed() -> DashboardConflictError:
    return DashboardConflictError("Review the current Gemini projects.", code="gemini_project_changed")


class GeminiPilot:
    def __init__(
        self,
        *,
        flow: GeminiOwnerFlow,
        projects_for: Callable[[str], tuple[GeminiProject, ...]],
        approved: Callable[[str, GeminiCatalogApproval], bool],
        route: ResolvedUpstreamRoute | None,
        allow_direct_egress: bool = False,
        route_resolver: Callable[[AsyncSession], Awaitable[ResolvedUpstreamRoute | None]] | None = None,
        expected_subject: str | None = None,
        allow_reconnect: bool = False,
    ) -> None:
        if route is None and route_resolver is None and allow_direct_egress is not True:
            raise ValueError("A Gemini egress route is required")
        if route is not None and route_resolver is not None:
            raise ValueError("Choose one Gemini egress policy")
        self._resolve = route_resolver
        self._subject = expected_subject
        self._renewal_enabled = allow_reconnect is True and bool(expected_subject)
        self._flow = flow
        self._projects = projects_for
        self._approved = approved
        self._route = route
        self._direct = allow_direct_egress
        self._choices: dict[str, _Selection] = {}
        self._logins: dict[str, _Login] = {}
        self._offers: dict[str, _SourceOffer] = {}
        self.catalog = GeminiPilotCatalog(self._client_choice)
        self.refresh = GeminiPilotRefresh(self._policy, self._permitted_models, self._current_route, self._direct)

    def _client_choice(self, actor: Operator, owner: ServingOwner, model: str) -> GeminiProject | None:
        for choice in self._policy(actor):
            if choice.project == owner.provider_project_id and model in self._permitted_models(
                actor, owner.identity_subject, choice
            ):
                return choice
        return None

    def _permitted_models(self, operator: Operator, subject: str | None, choice: GeminiProject) -> set[str]:
        if not subject or (self._subject is not None and subject != self._subject):
            return set()
        try:
            return {
                model
                for model in choice.models
                if self._approved(operator.user_id, GeminiCatalogApproval(subject, choice.project, model, None)) is True
            }
        except Exception:
            return set()

    async def account_setups(
        self, request: Request, principal: DashboardPrincipal, db: AsyncSession, rows: Sequence[ProviderAccount]
    ) -> dict[str, GeminiSourceSetup] | None:
        try:
            operator = self._operator(request, principal)
            await operator.verify(db)
        except (DashboardPermissionError, GeminiEnrollmentError):
            return None
        choices = {choice.project: choice for choice in self._policy(operator)}
        if not choices:
            return None
        candidates: dict[str, tuple[ServingOwner, GeminiProject, set[str]]] = {}
        for row in rows:
            if row.provider_key != ProviderKey.GEMINI.value or not is_gemini_enrollment_key(row.account_key):
                continue
            choice = choices.get(row.provider_project_id or "")
            if choice is None or not (allowed := self._permitted_models(operator, row.identity_subject, choice)):
                continue
            owner = ServingOwner.from_grant(
                row.provider_key,
                row.account_key,
                row.last_refresh,
                row.access_token_encrypted,
                row.provider_project_id,
                identity_subject=row.identity_subject,
            )
            candidates[row.account_key] = owner, choice, allowed
        if not candidates:
            return {}
        syncs, models = await model_observations(db, ProviderKey.GEMINI, list(candidates))
        source_ids = {gemini_source_id(choice.project) for _, choice, _ in candidates.values()}
        sources = {
            source.id: source for source in await db.scalars(select(ModelSource).where(ModelSource.id.in_(source_ids)))
        }
        current = await db.scalars(
            select(ProviderAccount)
            .where(
                ProviderAccount.provider_key == ProviderKey.GEMINI.value,
                ProviderAccount.account_key.in_(list(candidates)),
            )
            .execution_options(populate_existing=True)
        )
        try:
            await operator.verify(db)
        except GeminiEnrollmentError:
            return None
        policy = self._policy(operator)
        if not policy:
            return None
        result: dict[str, GeminiSourceSetup] = {}
        for account in current:
            key = account.account_key
            owner, choice, allowed = candidates[key]
            if choice not in policy or not owner.matches(
                account.provider_key,
                key,
                account.last_refresh,
                account.access_token_encrypted,
                account.provider_project_id,
                identity_subject=account.identity_subject,
            ):
                continue
            allowed &= self._permitted_models(operator, account.identity_subject, choice)
            if not allowed:
                continue
            status, public = gemini_setup_state(
                account,
                choice.project,
                sources.get(gemini_source_id(choice.project)),
                syncs.get(key),
                models.get(key, set()),
                allowed,
            )
            can_reconnect = (
                status in ("reauth_required", "grant_rejected")
                and self._renewal_enabled
                and (renewal := GeminiRenewal.eligible(account)) is not None
                and self._renewal_allowed(operator, renewal, choice)
            )
            result[key] = GeminiSourceSetup(
                label=choice.label,
                billing=choice.billing,
                status=status,
                models=public,
                can_reconnect=True if can_reconnect else None,
                refresh_ref=self.refresh.reference(operator, account, choice, allowed, syncs.get(key)),
            )
        return result

    async def _current_route(self, db: AsyncSession) -> ResolvedUpstreamRoute | None:
        if self._resolve is None:
            return self._route
        try:
            async with asyncio.timeout(10):
                route = await self._resolve(db)
        except Exception:
            raise GeminiOwnerError("gemini_owner_route_required") from None
        if route is None and not self._direct:
            raise GeminiOwnerError("gemini_owner_route_required")
        return route

    def is_origin(self, request: Request) -> bool:
        return request.url.scheme == "https" and request.url.netloc == urlsplit(self._flow.callback_uri).netloc

    def _operator(self, request: Request, principal: DashboardPrincipal) -> Operator:
        cookie = request.cookies.get(DASHBOARD_SESSION_COOKIE)
        session = get_dashboard_session_store().get(cookie)
        if (
            not self.is_origin(request)
            or principal.auth_mode != DashboardAuthMode.STANDARD
            or principal.role_slug != PresetRoleSlug.ADMIN.value
            or not principal.has(Permission.ACCOUNTS_WRITE)
            or not principal.has(Permission.CONVERSATIONS_READ)
            or not cookie
            or session is None
            or not session.is_user
            or not session.user_id
            or session.user_id != principal.user_id
            or session.session_generation is None
            or not session.password_verified
        ):
            raise DashboardPermissionError("Sign in as a dashboard administrator.")
        return Operator(
            session.user_id, sha256(cookie.encode()).hexdigest(), session.session_generation, session.expires_at
        )

    async def operator(self, request: Request, principal: DashboardPrincipal) -> Operator:
        operator = self._operator(request, principal)
        async with SessionLocal() as db:
            try:
                await operator.verify(db)
            except GeminiEnrollmentError:
                raise DashboardPermissionError("Dashboard session changed.", code="gemini_session_changed") from None
        return operator

    def _policy(self, operator: Operator) -> tuple[GeminiProject, ...]:
        if (
            shutdown.is_draining()
            or not shutdown.is_control_plane_task_admission_open()
            or operator.expires_at <= time()
        ):
            return ()
        try:
            choices = self._projects(operator.user_id)
            if len(choices) > 32 or len({p.label.casefold() for p in choices}) != len(choices):
                return ()
            ids = {p.project for p in choices}
            if len(ids) != len(choices) or any(
                raw in text.casefold() for raw in ids for p in choices for text in (p.label, *p.models)
            ):
                return ()
            return choices
        except Exception:
            return ()

    def _renewal_allowed(self, actor: Operator, renewal: GeminiRenewal, choice: GeminiProject) -> bool:
        owner = renewal.owner
        if (
            not self._renewal_enabled
            or not self._subject
            or self._subject != owner.identity_subject
            or choice.project != owner.provider_project_id
        ):
            return False
        try:
            return all(
                self._approved(actor.user_id, GeminiCatalogApproval(self._subject, choice.project, model, owner))
                is True
                for model in choice.models
            )
        except Exception:
            return False

    async def reconnect_choices(
        self, actor: Operator, account_key: str, last_refresh: datetime
    ) -> dict[str, GeminiProject]:
        if self._renewal_enabled:
            async with SessionLocal() as db:
                account = await db.get(ProviderAccount, (ProviderKey.GEMINI.value, account_key))
                if account is not None and account.last_refresh == to_utc_naive(last_refresh):
                    renewal = GeminiRenewal.eligible(account)
                    if renewal is not None:
                        for choice in self._policy(actor):
                            if self._renewal_allowed(actor, renewal, choice):
                                return self._select(actor, (choice,), renewal)
        raise DashboardConflictError("Review the current Gemini account.", code="gemini_reconnect_unavailable")

    async def _verify_renewal(
        self, db: AsyncSession, actor: Operator, renewal: GeminiRenewal, choice: GeminiProject
    ) -> None:
        account = await db.get(
            ProviderAccount, (ProviderKey.GEMINI.value, renewal.owner.account_key), populate_existing=True
        )
        if (
            account is None
            or GeminiRenewal.eligible(account) != renewal
            or not self._renewal_allowed(actor, renewal, choice)
        ):
            raise GeminiOwnerError("gemini_reconnect_unavailable")

    def choices(self, operator: Operator) -> dict[str, GeminiProject]:
        return self._select(operator, self._policy(operator), None)

    def _select(
        self, operator: Operator, projects: tuple[GeminiProject, ...], renewal: GeminiRenewal | None
    ) -> dict[str, GeminiProject]:
        now = asyncio.get_running_loop().time()
        self._choices = {key: item for key, item in self._choices.items() if item.deadline > now}
        if len(self._choices) >= 64 and operator.binding not in self._choices:
            raise DashboardConflictError("Too many pending selections.", code="gemini_owner_busy")
        options = {secrets.token_urlsafe(32): p for p in projects}
        self._choices[operator.binding] = _Selection(now + 300, options, renewal)
        return options

    async def start(self, operator: Operator, ref: str, model: str, *, reconnect: bool = False) -> tuple[str, str]:
        loop = asyncio.get_running_loop()
        options = self._choices.get(operator.binding)
        if options is None or options.deadline <= loop.time() or reconnect != (options.renewal is not None):
            raise _changed()
        choice = options.projects.get(ref)
        if choice is None or choice not in self._policy(operator) or model not in choice.models:
            raise _changed()
        async with SessionLocal() as db:
            route = await self._current_route(db)
            if options.renewal is not None:
                await self._verify_renewal(db, operator, options.renewal, choice)
            await operator.verify_for_sign_in(db)
        if self._choices.get(operator.binding) is not options or options.deadline <= loop.time():
            raise _changed()
        if choice not in self._policy(operator):
            raise _changed()
        if (
            len(self._logins) >= 8
            or any(item.operator == operator for item in self._logins.values())
            or (len(self._offers) + len(self._logins) >= 64 and operator.binding not in self._offers)
        ):
            raise DashboardConflictError("Sign-in pending.", code="gemini_owner_busy")
        link = self._flow.begin(
            session_binding=operator.binding, project=choice.project, expected_subject=self._subject
        )
        state = parse_qs(urlsplit(link).query)["state"][0]
        flow_id = secrets.token_urlsafe(32)
        del self._choices[operator.binding]
        self._discard_offer(operator.binding)
        expiry = loop.call_later(600, self._discard, flow_id)
        self._logins[flow_id] = _Login(operator, choice, model, state, expiry, route, options.renewal)
        return flow_id, link

    def _discard(self, flow_id: str) -> None:
        attempt = self._logins.pop(flow_id, None)
        if attempt is not None:
            attempt.expiry.cancel()
            attempt.code = None
            self._flow.discard(session_binding=attempt.operator.binding, state=attempt.state)

    def close(self) -> None:
        for flow_id in list(self._logins):
            self._discard(flow_id)
        for binding in list(self._offers):
            self._discard_offer(binding)
        self._choices.clear()
        self.catalog.close()
        self.refresh.close()

    def _discard_offer(self, binding: str) -> None:
        offer = self._offers.pop(binding, None)
        if offer is not None:
            offer.expiry.cancel()

    def _offer(self, operator: Operator) -> _SourceOffer:
        offer = self._offers.get(operator.binding)
        if (
            offer is None
            or offer.operator != operator
            or offer.processing
            or offer.expiry.when() <= asyncio.get_running_loop().time()
        ):
            raise _expired_offer()
        return offer

    def _source_approved(self, offer: _SourceOffer) -> bool:
        owner = offer.owner
        actor = offer.operator
        if (
            self._offers.get(actor.binding) is not offer
            or offer.expiry.when() <= asyncio.get_running_loop().time()
            or not owner.identity_subject
            or owner.provider_project_id != offer.choice.project
            or offer.choice not in self._policy(actor)
            or offer.model not in offer.choice.models
        ):
            return False
        scope = GeminiCatalogApproval(owner.identity_subject, offer.choice.project, offer.model, None)
        try:
            return self._approved(actor.user_id, scope) is True
        except Exception:
            return False

    def preview_source(self, operator: Operator, flow_id: str) -> tuple[str, GeminiProject, str]:
        offer = self._offer(operator)
        if offer.flow_id != flow_id:
            raise _expired_offer()
        if not self._source_approved(offer):
            raise _changed()
        offer.ref = secrets.token_urlsafe(32)
        return offer.ref, offer.choice, offer.public_model

    async def prepare_source(self, operator: Operator, ref: str) -> tuple[str, str]:
        offer = self._offer(operator)
        if offer.ref is None or not secrets.compare_digest(offer.ref, ref):
            raise _expired_offer()
        offer.ref = None
        offer.processing = True

        async def approved(owner: ServingOwner) -> str | None:
            if owner == offer.owner and self._source_approved(offer):
                return offer.choice.project
            return None

        async def verify(session: AsyncSession) -> None:
            await operator.verify(session, lock=True)

        try:
            project = GeminiProjectSource(offer.owner, SessionLocal, approved)
            source_id = await project.prepare_model(offer.model, verify_operator=verify)
        except ModelSourceForwardingError as exc:
            error = exc.payload.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            if code not in (
                "gemini_source_assigned",
                "gemini_source_disabled",
                "gemini_source_conflict",
                "gemini_api_not_approved",
                "gemini_model_unavailable",
            ):
                code = "gemini_source_unavailable"
            raise GeminiEnrollmentError(code) from None
        finally:
            offer.processing = False
        if self._offers.get(operator.binding) is offer:
            self._discard_offer(operator.binding)
        return source_id, offer.public_model

    def _get(self, operator: Operator, flow_id: str) -> _Login:
        item = self._logins.get(flow_id)
        if item is None or item.operator != operator or item.expiry.when() <= asyncio.get_running_loop().time():
            raise _unknown()
        return item

    def receive(self, operator: Operator, state: str, code: str | None) -> None:
        for flow_id, item in self._logins.items():
            if item.state == state and item.operator == operator and not (item.code or item.denied or item.processing):
                self._get(operator, flow_id)
                if item.choice not in self._policy(operator):
                    self._discard(flow_id)
                    raise _changed()
                item.code = code
                item.denied = code is None
                return
        raise _unknown()

    def cancel(self, operator: Operator, flow_id: str) -> None:
        self._get(operator, flow_id)
        self._discard(flow_id)

    async def poll(self, operator: Operator, flow_id: str) -> tuple[GeminiEnrollment, str] | None:
        item = self._get(operator, flow_id)
        if item.processing:
            raise _unknown()
        if item.choice not in self._policy(operator):
            self._discard(flow_id)
            raise _changed()
        if item.code is None and not item.denied:
            return None
        item.processing = True
        try:
            if item.denied:
                raise GeminiOwnerError("gemini_owner_denied")

            async def verify_access() -> None:
                async with SessionLocal() as db:
                    await operator.verify_for_sign_in(db)
                    if await self._current_route(db) != item.route:
                        raise GeminiOwnerError("gemini_owner_route_required")
                    if item.renewal is not None:
                        await self._verify_renewal(db, operator, item.renewal, item.choice)
                if (
                    self._logins.get(flow_id) is not item
                    or item.expiry.when() <= asyncio.get_running_loop().time()
                    or item.choice not in self._policy(operator)
                ):
                    raise GeminiOwnerError("gemini_project_changed")

            proof = await self._flow.complete(
                session_binding=operator.binding,
                state=item.state,
                code=item.code,
                route=item.route,
                allow_direct_egress=self._direct,
                verify_access=verify_access,
            )
            item.code = None
            target = item.renewal.owner if item.renewal is not None else None
            scope = GeminiCatalogApproval(proof.subject, proof.project, item.model, target)

            def approval() -> GeminiCatalogApproval | None:
                if (
                    self._logins.get(flow_id) is item
                    and item.choice in self._policy(operator)
                    and item.expiry.when() > asyncio.get_running_loop().time()
                    and proof.project == item.choice.project
                    and self._approved(operator.user_id, scope) is True
                ):
                    return scope
                return None

            async def verify_writer(session: AsyncSession) -> None:
                await operator.verify(session, lock=True)
                if await self._current_route(session) != item.route:
                    raise GeminiEnrollmentError("gemini_owner_route_required")

            result = await enroll_gemini(
                proof,
                model=item.model,
                reconnect=target,
                renewal=item.renewal,
                current_approval=approval,
                session_factory=SessionLocal,
                encryptor=TokenEncryptor(),
                route=item.route,
                allow_direct_egress=self._direct,
                verify_operator=verify_writer,
                verify_page_access=verify_access,
            )
            if result.created and self._logins.get(flow_id) is item:
                self._discard_offer(operator.binding)
                expiry = asyncio.get_running_loop().call_later(300, self._discard_offer, operator.binding)
                self._offers[operator.binding] = _SourceOffer(
                    operator, flow_id, result.owner, item.choice, item.model, expiry
                )
            return result, item.model
        finally:
            self._discard(flow_id)
