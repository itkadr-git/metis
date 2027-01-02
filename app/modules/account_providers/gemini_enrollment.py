"""Commit a verified Gemini grant only after its approved project lists the selected model."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import REAL_CLOCK, REAL_SCHEDULER, Clock, Scheduler
from app.core.crypto import TokenEncryptor
from app.core.upstream_proxy import ResolvedUpstreamRoute
from app.core.utils.time import to_utc_naive, utcnow
from app.db.models import ProviderAccount
from app.modules.account_providers.catalog_repository import record_imported_inventory
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.gemini_auth import GeminiOwnerError, GeminiOwnerProof
from app.modules.account_providers.onboarding import (
    GEMINI_ACCOUNT_PREFIX,
    ProviderAccountImport,
    ProviderAccountOnboardingService,
    is_gemini_enrollment_key,
)
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.serving import ServingOwner
from app.modules.account_providers.states import ProviderAccountState
from app.modules.dashboard_users.repository import normalize_email
from app.modules.model_sources.forwarding import SOURCE_CONNECT_DEADLINE_SECONDS, ModelSourceForwardingError
from app.modules.model_sources.gemini_mapping import valid_gemini_project, valid_gemini_slug
from app.modules.model_sources.gemini_transport import fetch_gemini_models

_PROVIDER = ProviderKey.GEMINI
_CONFLICT = "gemini_identity_conflict"
_CATALOG_ERRORS = frozenset(
    {
        "gemini_project_denied",
        "gemini_grant_rejected",
        "gemini_quota_exhausted",
        "gemini_rate_limited",
        "model_source_unreachable",
        "model_source_timeout",
    }
)


class GeminiEnrollmentError(Exception):
    """Fixed reason for the trusted caller, independent of provider and storage details."""


def catalog_failure(exc: ModelSourceForwardingError) -> GeminiEnrollmentError:
    error = exc.payload.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, str) and code in _CATALOG_ERRORS:
        return GeminiEnrollmentError(code)
    return GeminiEnrollmentError("gemini_catalog_unavailable")


@dataclass(frozen=True, slots=True, repr=False)
class GeminiCatalogApproval:
    subject: str
    project: str
    model: str
    reconnect: ServingOwner | None


@dataclass(frozen=True, slots=True, repr=False)
class GeminiEnrollment:
    owner: ServingOwner
    created: bool
    previous_state: ProviderAccountState | None
    state: ProviderAccountState
    models: tuple[str, ...]


@dataclass(frozen=True, slots=True, repr=False)
class GeminiRenewal:
    owner: ServingOwner
    state: str
    expires_at: datetime | None

    @classmethod
    def eligible(cls, account: ProviderAccount) -> GeminiRenewal | None:
        if account.provider_key != _PROVIDER.value or not is_gemini_enrollment_key(account.account_key):
            return None
        if account.state != ProviderAccountState.REAUTH_REQUIRED.value and (
            account.state != ProviderAccountState.ACTIVE.value
            or (account.access_expires_at is not None and account.access_expires_at > utcnow())
        ):
            return None
        owner = ServingOwner.from_grant(
            account.provider_key,
            account.account_key,
            account.last_refresh,
            account.access_token_encrypted,
            account.provider_project_id,
            identity_subject=account.identity_subject,
        )
        return cls(owner, account.state, account.access_expires_at)


def _check_target(
    rows: Sequence[ProviderAccount],
    proof: GeminiOwnerProof,
    key: str,
    target: ServingOwner | None,
    renewal: GeminiRenewal | None,
) -> None:
    hint = normalize_email(proof.email)
    current = None
    for row in rows:
        if row.account_key == key:
            current = row
        elif row.identity_subject == proof.subject or (hint is not None and normalize_email(row.email) == hint):
            raise GeminiEnrollmentError(_CONFLICT)
    if renewal is not None and (
        renewal.owner != target or current is None or GeminiRenewal.eligible(current) != renewal
    ):
        raise GeminiEnrollmentError("gemini_reconnect_unavailable")
    if target is None:
        if current is not None:
            raise GeminiEnrollmentError(_CONFLICT)
        return
    if (
        current is None
        or current.identity_subject != proof.subject
        or not target.matches(
            current.provider_key,
            current.account_key,
            current.last_refresh,
            current.access_token_encrypted,
            current.provider_project_id,
            identity_subject=current.identity_subject,
        )
    ):
        raise GeminiEnrollmentError(_CONFLICT)
    if current.state in (ProviderAccountState.BANNED.value, ProviderAccountState.RETIRED.value):
        raise GeminiEnrollmentError("gemini_account_inactive")


async def enroll_gemini(
    proof: GeminiOwnerProof,
    *,
    model: str,
    reconnect: ServingOwner | None,
    current_approval: Callable[[], GeminiCatalogApproval | None],
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    route: ResolvedUpstreamRoute | None,
    allow_direct_egress: bool = False,
    verify_operator: Callable[[AsyncSession], Awaitable[None]] | None = None,
    verify_page_access: Callable[[], Awaitable[None]] | None = None,
    renewal: GeminiRenewal | None = None,
    clock: Clock = REAL_CLOCK,
    scheduler: Scheduler = REAL_SCHEDULER,
) -> GeminiEnrollment:
    if not valid_gemini_project(proof.project):
        raise GeminiEnrollmentError("gemini_project_required")
    if not valid_gemini_slug(model):
        raise GeminiEnrollmentError("gemini_model_unavailable")
    if reconnect is not None and (
        reconnect.provider_key != _PROVIDER.value
        or reconnect.provider_project_id != proof.project
        or not is_gemini_enrollment_key(reconnect.account_key)
    ):
        raise GeminiEnrollmentError(_CONFLICT)
    key = reconnect.account_key if reconnect is not None else GEMINI_ACCOUNT_PREFIX + uuid4().hex
    expected = GeminiCatalogApproval(proof.subject, proof.project, model, reconnect)

    def check_approval() -> None:
        if to_utc_naive(clock.now()) >= proof.expires_at:
            raise GeminiEnrollmentError("gemini_grant_expired")
        try:
            approved = current_approval()
        except Exception:
            raise GeminiEnrollmentError("gemini_approval_unavailable") from None
        if approved != expected:
            raise GeminiEnrollmentError("gemini_api_not_approved")

    async def verify_page() -> None:
        check_approval()
        if verify_page_access is not None:
            await verify_page_access()
            check_approval()

    check_approval()
    try:
        async with scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS), session_factory() as session:
            rows = await ProviderAccountRepository(session, encryptor).list(_PROVIDER)
            _check_target(rows, proof, key, reconnect, renewal)
        models = await fetch_gemini_models(
            access_token=proof.access_token,
            project=proof.project,
            verify=verify_page,
            route=route,
            allow_direct_egress=allow_direct_egress,
            scheduler=scheduler,
        )
        check_approval()
        if model not in models:
            raise GeminiEnrollmentError("gemini_model_unavailable")
        async with scheduler.timeout(SOURCE_CONNECT_DEADLINE_SECONDS), session_factory() as session, session.begin():
            repository = ProviderAccountRepository(session, encryptor)
            locked = await repository.lock_accounts_for_import(_PROVIDER)
            if verify_operator is not None:
                await verify_operator(session)
            _check_target(locked, proof, key, reconnect, renewal)
            check_approval()
            account = await ProviderAccountOnboardingService(repository).onboard_account(
                ProviderAccountImport(
                    provider_key=_PROVIDER,
                    account_key=key,
                    identity_subject=proof.subject,
                    email=proof.email,
                    access_token=proof.access_token,
                    refresh_token=proof.refresh_token,
                    access_expires_at=proof.expires_at,
                    provider_project_id=proof.project,
                ),
                commit=False,
            )
            saved = await repository.get(_PROVIDER, key)
            if saved is None or account.created != (reconnect is None):
                raise GeminiEnrollmentError(_CONFLICT)
            owner = ServingOwner.from_grant(
                saved.provider_key,
                key,
                saved.last_refresh,
                saved.access_token_encrypted,
                saved.provider_project_id,
                identity_subject=saved.identity_subject,
            )
            await record_imported_inventory(session, _PROVIDER, key, saved.last_refresh, models)
            await session.flush()
            if verify_operator is not None:
                await verify_operator(session)
            check_approval()
        return GeminiEnrollment(owner, account.created, account.previous_state, account.snapshot.state, models)
    except GeminiEnrollmentError:
        raise
    except GeminiOwnerError as exc:
        reason = str(exc)
        if reason in (
            "gemini_owner_route_required",
            "gemini_session_changed",
            "gemini_project_changed",
            "gemini_reconnect_unavailable",
        ):
            raise GeminiEnrollmentError(reason) from None
        raise GeminiEnrollmentError("gemini_enrollment_unavailable") from None
    except ModelSourceForwardingError as exc:
        raise catalog_failure(exc) from None
    except Exception:
        raise GeminiEnrollmentError("gemini_enrollment_unavailable") from None
