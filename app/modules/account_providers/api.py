"""Operator-facing dashboard HTTP surface for the provider account store.

Expose account and activation lists, import, deletion and lifecycle
transitions. Responses include identity, lifecycle, timestamps and subscription
setup facts. Credential material is never serialized. Validation failures
use the generic dashboard envelope without echoing field values.

Every route sits behind the dashboard session plus admin access, and every
mutation additionally requires dashboard write access and writes one audit
event, mirroring the autologin and accounts surfaces.

The state route moves one account along the frozen declared transition
graph (`states.ACCOUNT_STATE_TRANSITIONS`): a same-state request is an
idempotent no-op, an undeclared move answers the safe 409 envelope, and the
request schema carries a target state only -- no token is accepted, echoed
or rewritten, and the store write touches the state column alone. This
surface stays out of request routing and account selection. Cursor browser
approval and manual personal-key imports use the same verified onboarding.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from hashlib import sha256
from re import fullmatch
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.service import AuditActor, AuditService, AuditTarget
from app.core.auth.dashboard_access import DashboardPrincipal, Permission, PresetRoleSlug
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_permission,
    require_dashboard_write_access,
    set_dashboard_error_format,
    validate_dashboard_session,
)
from app.core.clients.cursor import CursorClientError
from app.core.crypto import TokenEncryptor
from app.core.exceptions import (
    AppError,
    DashboardBadRequestError,
    DashboardConflictError,
    DashboardNotFoundError,
    DashboardPermissionError,
    DashboardServiceUnavailableError,
    DashboardUpstreamError,
)
from app.core.utils.json_guards import is_json_mapping
from app.core.utils.time import utcnow
from app.db.models import ProviderAccount
from app.db.session import SessionLocal, get_session
from app.modules.account_providers.activations import ProviderActivationRepository
from app.modules.account_providers.cursor import CursorAccountOnboardingService
from app.modules.account_providers.cursor_approval import CursorApprovals
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.errors import (
    AccountProviderError,
    CursorIdentityConflictError,
    InvalidAccountIdentityError,
    ProviderStateTransitionError,
    UnknownProviderError,
)
from app.modules.account_providers.gemini_web_profiles import list_web_profiles
from app.modules.account_providers.onboarding import (
    DuplicateProviderAccountIdentityError,
    IncompleteProviderAccountCredentialsError,
    OnboardedProviderAccount,
    ProviderAccountImport,
    ProviderAccountOnboardingService,
    gemini_manual_conflict,
    is_gemini_enrollment_key,
)
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.account_providers.schemas import (
    CursorAccountOnboardRequest,
    CursorAccountOnboardResponse,
    CursorLoginCancelled,
    CursorLoginPending,
    CursorLoginRequest,
    CursorLoginStartRequest,
    CursorLoginStartResponse,
    CursorLoginSuccess,
    CursorUsageView,
    GeminiWebProfilesResponse,
    GeminiWebProfileView,
    GrokProbeRequest,
    GrokProbeResponse,
    ProviderAccountDeleteResponse,
    ProviderAccountOnboardRequest,
    ProviderAccountOnboardResponse,
    ProviderAccountsResponse,
    ProviderAccountStateRequest,
    ProviderAccountStateResponse,
    ProviderAccountView,
    ProviderActivationsResponse,
    ProviderActivationView,
)
from app.modules.account_providers.serving import ServingOwner
from app.modules.account_providers.states import ProviderAccountState, ProviderActivationState
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeyInvalidError, ApiKeysService
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE
from app.modules.model_sources import grok_serving
from app.modules.model_sources.catalog import grok_source_upstream_model_id
from app.modules.model_sources.cursor_catalog import cursor_source_setups
from app.modules.model_sources.forwarding import (
    ERROR_MODEL_SOURCE_RESPONSE_FAILED,
    ERROR_MODEL_SOURCE_RESPONSE_INVALID,
    ERROR_MODEL_SOURCE_STREAM_TRUNCATED,
    ModelSourceForwardingError,
)
from app.modules.model_sources.grok_onboarding import grok_source_setups
from app.modules.model_sources.selection import (
    allowed_source_ids_for_api_key,
    effective_model_for_api_key,
    grok_owned_model_candidates,
    select_responses_model_source,
)

router = APIRouter(
    prefix="/api/provider-accounts",
    tags=["dashboard"],
    dependencies=[Depends(validate_dashboard_session), Depends(set_dashboard_error_format)],
)


class ProviderAccountsContext:
    """Request-scoped store, onboarding service and encryptor."""

    __slots__ = ("session", "repository", "service")

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = ProviderAccountRepository(session, TokenEncryptor())
        self.service = ProviderAccountOnboardingService(self.repository)


def get_provider_accounts_context(session: AsyncSession = Depends(get_session)) -> ProviderAccountsContext:
    return ProviderAccountsContext(session)


def _dashboard_error(exc: AccountProviderError) -> AppError:
    """Map one framework error onto its safe dashboard envelope.

    The framework error contract keeps credentials and request contents out
    of every message, so the message text itself is safe to surface; the
    mapping decides only the status and the stable error code.
    """

    if isinstance(exc, UnknownProviderError):
        return DashboardNotFoundError(f"Unknown account provider: {exc.provider_key}", code="unknown_provider")
    if isinstance(exc, ProviderStateTransitionError):
        return DashboardConflictError(str(exc), code="provider_state_transition_invalid")
    if isinstance(exc, CursorIdentityConflictError):
        return DashboardConflictError(str(exc), code="cursor_identity_conflict")
    if isinstance(exc, DuplicateProviderAccountIdentityError):
        return DashboardConflictError(str(exc), code="duplicate_provider_identity")
    if isinstance(exc, IncompleteProviderAccountCredentialsError):
        return DashboardBadRequestError(str(exc), code="incomplete_provider_account_credentials")
    if isinstance(exc, InvalidAccountIdentityError):
        return DashboardBadRequestError(str(exc), code="invalid_account_identity")
    return DashboardConflictError(str(exc), code="provider_account_rejected")


def _view(repository: ProviderAccountRepository, row: ProviderAccount) -> ProviderAccountView:
    # to_snapshot re-resolves the provider through the registry and maps the
    # stored state onto the declared enum, so a row corrupted outside the
    # repository fails closed instead of leaking an undeclared value.
    snapshot = repository.to_snapshot(row)
    return ProviderAccountView(
        provider=snapshot.provider.key.value,
        account_key=snapshot.account_key,
        state=snapshot.state,
        email=row.email,
        display_name=row.display_name,
        identity_subject=None
        if row.provider_key == ProviderKey.GEMINI.value and is_gemini_enrollment_key(row.account_key)
        else row.identity_subject,
        last_refresh=row.last_refresh,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _target_id(provider: str, account_key: str) -> str:
    target = f"{provider}:{account_key}"
    if len(target) <= 128:
        return target
    return f"{provider}:sha256:{sha256(account_key.encode('utf-8')).hexdigest()}"


@router.get("", response_model=ProviderAccountsResponse)
async def list_provider_accounts(
    request: Request,
    response: Response,
    provider: str | None = Query(default=None, min_length=1, max_length=64),
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    context: ProviderAccountsContext = Depends(get_provider_accounts_context),
) -> ProviderAccountsResponse:
    try:
        rows = await context.repository.list(provider)
    except AccountProviderError as exc:
        raise _dashboard_error(exc) from exc
    grok_setups = await grok_source_setups(context.session, rows)
    cursor_setups = await cursor_source_setups(context.session, rows)
    pilot = getattr(request.app.state, "gemini_pilot", None)
    gemini_setups = None
    if pilot is not None:
        response.headers["Cache-Control"] = "private, no-store"
        gemini_setups = await pilot.account_setups(request, principal, context.session, rows)
    # The pilot refreshes stored grants. Render lifecycle and setup from the same rows.
    accounts = [_view(context.repository, row) for row in rows]
    for account, row in zip(accounts, rows, strict=True):
        if account.provider == ProviderKey.GROK.value:
            account.source_setup = grok_setups.get(account.account_key)
        elif account.provider == ProviderKey.CURSOR.value:
            account.source_setup = cursor_setups.get(account.account_key)
        elif account.provider == ProviderKey.GEMINI.value and gemini_setups is not None:
            account.gemini_setup = gemini_setups.get(account.account_key)
        if account.source_setup is not None and principal.has(Permission.ACCOUNTS_WRITE):
            account.provider_account_ref = row.request_log_ref
    return ProviderAccountsResponse(accounts=accounts, gemini_onboarding=True if gemini_setups is not None else None)


@router.get("/gemini-web-profiles", response_model=GeminiWebProfilesResponse)
async def list_gemini_web_profiles(
    request: Request,
    response: Response,
    include_sessions: bool = Query(default=False, alias="includeSessions"),
    principal: DashboardPrincipal = Depends(require_dashboard_permission(Permission.ACCOUNTS_READ)),
    session: AsyncSession = Depends(get_session),
) -> GeminiWebProfilesResponse:
    if not principal.user_id or principal.role_slug != PresetRoleSlug.ADMIN.value:
        raise DashboardPermissionError("Sign in as a dashboard administrator.")
    response.headers["Cache-Control"] = "private, no-store"
    rows = await list_web_profiles(session)
    registry = getattr(request.app.state, "gemini_web_sessions", None) if include_sessions else None
    return GeminiWebProfilesResponse(
        sessions_enabled=registry is not None if include_sessions else None,
        profiles=[
            GeminiWebProfileView(
                number=row.number,
                email=row.email,
                imported_at=row.imported_at,
                status=registry.profile_state(row) if registry is not None else "unverified",
            )
            for row in rows
        ],
    )


@router.get("/activations", response_model=ProviderActivationsResponse)
async def list_provider_activations(
    provider: str | None = Query(default=None, min_length=1, max_length=64),
    account_key: str | None = Query(default=None, alias="accountKey", min_length=1, max_length=512),
    _admin_access: DashboardPrincipal = Depends(require_dashboard_admin_access),
    context: ProviderAccountsContext = Depends(get_provider_accounts_context),
) -> ProviderActivationsResponse:
    try:
        rows = await ProviderActivationRepository(context.session).list(provider, account_key=account_key)
    except AccountProviderError as exc:
        raise _dashboard_error(exc) from exc
    return ProviderActivationsResponse(
        activations=[
            ProviderActivationView(
                provider=row.provider_key,
                account_key=row.account_key,
                program=row.program,
                state=ProviderActivationState(row.state),
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
            for row in rows
        ]
    )


@router.post("/onboard", response_model=ProviderAccountOnboardResponse)
async def onboard_provider_account(
    payload: ProviderAccountOnboardRequest,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: ProviderAccountsContext = Depends(get_provider_accounts_context),
) -> ProviderAccountOnboardResponse:
    try:
        if payload.provider == ProviderKey.CURSOR.value:
            await CursorAccountOnboardingService(context.repository).guard_manual_import(
                payload.account_key, payload.identity_subject
            )
        elif payload.provider == ProviderKey.GEMINI.value and await gemini_manual_conflict(
            context.repository, payload.account_key, payload.email
        ):
            raise DashboardConflictError(
                "Review the existing Gemini account before importing.", code="gemini_identity_conflict"
            )
        result = await context.service.onboard_account(
            ProviderAccountImport(
                provider_key=payload.provider,
                account_key=payload.account_key,
                access_token=payload.access_token,
                refresh_token=payload.refresh_token,
                id_token=payload.id_token,
                email=payload.email,
                display_name=payload.display_name,
                identity_subject=payload.identity_subject,
            )
        )
    except AccountProviderError as exc:
        raise _dashboard_error(exc) from exc
    return await _finish_onboarding(context, request, principal, result, "provider_account_onboarded")


@router.post("/cursor/onboard", response_model=CursorAccountOnboardResponse)
async def onboard_cursor_account(
    payload: CursorAccountOnboardRequest,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: ProviderAccountsContext = Depends(get_provider_accounts_context),
) -> CursorAccountOnboardResponse:
    return await _import_cursor_account(context, request, principal, payload.api_key, account_key=payload.account_key)


_CURSOR_APPROVAL_COOKIE = "metis_cursor_approval"


def _cursor_owner(request: Request, response: Response, principal: DashboardPrincipal, *, start: bool = False) -> bytes:
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    session = request.cookies.get(DASHBOARD_SESSION_COOKIE)
    browser = request.cookies.get(_CURSOR_APPROVAL_COOKIE)
    # Header-authenticated and local administrators may not have a dashboard cookie.
    if not session and start:
        if not browser or not fullmatch(r"[A-Za-z0-9_-]{43}", browser):
            browser = secrets.token_urlsafe(32)
        response.set_cookie(
            _CURSOR_APPROVAL_COOKIE,
            browser,
            path="/api/provider-accounts/cursor/auth",
            max_age=240,
            secure=request.url.scheme == "https",
            httponly=True,
            samesite="strict",
        )
    identity = [
        principal.auth_mode,
        principal.auth_method,
        principal.user_id,
        principal.actor,
        session,
        None if session else browser,
    ]
    return sha256(json.dumps(identity).encode()).digest()


@router.post("/cursor/auth/start")
async def start_cursor_approval(
    payload: CursorLoginStartRequest,
    request: Request,
    response: Response,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
) -> CursorLoginStartResponse:
    owner = _cursor_owner(request, response, principal, start=True)
    approvals: CursorApprovals = request.app.state.cursor_approvals
    link = await approvals.start(owner)
    return CursorLoginStartResponse(
        flow_id=link.flow_id, verification_url=link.url, interval_seconds=2, expires_in_seconds=link.seconds
    )


@router.post("/cursor/auth/poll")
async def poll_cursor_approval(
    payload: CursorLoginRequest,
    request: Request,
    response: Response,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: ProviderAccountsContext = Depends(get_provider_accounts_context),
) -> CursorLoginPending | CursorLoginSuccess:
    owner = _cursor_owner(request, response, principal)
    approvals: CursorApprovals = request.app.state.cursor_approvals
    async with approvals.claim(owner, payload.flow_id) as grant:
        if grant is None:
            return CursorLoginPending()
        result = await _import_cursor_account(
            context, request, principal, grant.api_key, before_write=grant.before_write
        )
        return CursorLoginSuccess(result=result)


@router.post("/cursor/auth/cancel")
async def cancel_cursor_approval(
    payload: CursorLoginRequest,
    request: Request,
    response: Response,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
) -> CursorLoginCancelled:
    owner = _cursor_owner(request, response, principal)
    approvals: CursorApprovals = request.app.state.cursor_approvals
    await approvals.cancel(owner, payload.flow_id)
    return CursorLoginCancelled()


async def _import_cursor_account(
    context: ProviderAccountsContext,
    request: Request,
    principal: DashboardPrincipal,
    api_key: str,
    *,
    account_key: str | None = None,
    before_write: Callable[[], None] | None = None,
) -> CursorAccountOnboardResponse:
    try:
        result = await CursorAccountOnboardingService(context.repository).onboard_account(
            api_key=api_key, account_key=account_key, before_write=before_write
        )
    except CursorClientError as exc:
        raise DashboardUpstreamError(exc.message, code=exc.code) from None
    except AccountProviderError as exc:
        raise _dashboard_error(exc) from exc
    except SQLAlchemyError:
        raise DashboardServiceUnavailableError(
            "Cursor account could not be stored", code="cursor_onboarding_unavailable"
        ) from None
    stored = await _finish_onboarding(context, request, principal, result.account, "cursor_provider_account_onboarded")
    stored.account.source_setup = result.setup
    return CursorAccountOnboardResponse(
        account=stored.account,
        created=stored.created,
        previous_state=stored.previous_state,
        usage=CursorUsageView.model_validate(result.usage),
    )


async def _finish_onboarding(
    context: ProviderAccountsContext,
    request: Request,
    principal: DashboardPrincipal,
    result: OnboardedProviderAccount,
    action: str,
) -> ProviderAccountOnboardResponse:
    provider = result.snapshot.provider.key.value
    account_key = result.snapshot.account_key
    AuditService.log_async(
        action,
        actor_ip=request.client.host if request.client else None,
        actor=AuditActor.from_principal(principal),
        target=AuditTarget("provider_account", _target_id(provider, account_key)),
        details={
            "provider": provider,
            "account_key": account_key,
            "created": result.created,
            "previous_state": None if result.previous_state is None else result.previous_state.value,
        },
    )
    return ProviderAccountOnboardResponse(
        account=ProviderAccountView(
            provider=provider,
            account_key=account_key,
            state=result.snapshot.state,
            email=result.metadata.email,
            display_name=result.metadata.display_name,
            identity_subject=result.metadata.identity_subject,
            last_refresh=result.metadata.last_refresh,
            created_at=result.metadata.created_at,
            updated_at=result.metadata.updated_at,
        ),
        created=result.created,
        previous_state=result.previous_state,
    )


_GROK_PROBE_ERROR_CODES = frozenset(
    {
        ERROR_MODEL_SOURCE_RESPONSE_FAILED,
        ERROR_MODEL_SOURCE_RESPONSE_INVALID,
        ERROR_MODEL_SOURCE_STREAM_TRUNCATED,
        "grok_account_changed",
        "grok_client_version_outdated",
        "grok_free_usage_exhausted",
        "grok_owner_unavailable",
        "grok_payment_required",
        "grok_rate_limited",
        "grok_upstream_error",
        "invalid_upstream_response",
        "model_source_busy",
        "model_source_credentials_error",
        "model_source_idle_timeout",
        "model_source_lookup_unavailable",
        "model_source_timeout",
        "model_source_unreachable",
    }
)


def _grok_probe_error_code(exc: ModelSourceForwardingError) -> str:
    error = exc.payload.get("error")
    code = error.get("code") if is_json_mapping(error) else None
    return code if isinstance(code, str) and code in _GROK_PROBE_ERROR_CODES else "grok_upstream_error"


@router.post("/grok/probe", response_model=GrokProbeResponse)
async def probe_grok_account(
    payload: GrokProbeRequest,
    response: Response,
    _admin_access: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
) -> GrokProbeResponse:
    provider = ProviderKey.GROK.value
    model = payload.model
    try:
        async with SessionLocal() as session:
            repository = ProviderAccountRepository(session, TokenEncryptor())
            account = await repository.get(provider, payload.account_key)
            if account is None:
                raise DashboardNotFoundError("Unknown Grok account", code="provider_account_not_found")
            if account.state != ProviderAccountState.ACTIVE.value:
                raise DashboardConflictError("Grok account is not active", code="account_inactive")
            owner = ServingOwner.from_grant(
                provider,
                account.account_key,
                account.last_refresh,
                account.access_token_encrypted,
                account.provider_project_id,
            )
            setup = (await grok_source_setups(session, [account]))[account.account_key]
            if setup.status != "configured" or setup.source_id is None:
                raise DashboardConflictError("Grok source setup is not configured", code=setup.status)
            if model not in setup.models or not grok_owned_model_candidates(model):
                raise DashboardPermissionError("Model is not available for this Grok account", code="model_not_allowed")
            try:
                key = await ApiKeysService(ApiKeysRepository(session)).get_key_by_id(payload.api_key_id)
            except ApiKeyInvalidError:
                raise DashboardPermissionError("An active API key is required", code="invalid_api_key") from None
        if setup.source_id not in (allowed_source_ids_for_api_key(key) or set()):
            raise DashboardPermissionError(
                "API key is not assigned to the Grok source", code="model_source_not_assigned"
            )
        selected = (
            await select_responses_model_source(model, key, require_streaming=True)
            if effective_model_for_api_key(key, model) == model
            else None
        )
    except SQLAlchemyError:
        raise DashboardServiceUnavailableError(
            "Grok probe eligibility could not be verified", code="model_source_lookup_unavailable"
        ) from None
    if selected is None or selected[0].id != setup.source_id:
        raise DashboardPermissionError("API key cannot use this Grok model", code="model_not_allowed")
    actual_model = grok_source_upstream_model_id(*selected)
    if actual_model is None:
        raise DashboardConflictError("Grok source has no usable model mapping", code="source_invalid")

    started_at = utcnow()
    probe_id = str(uuid4())
    outcome: Literal["success", "incomplete", "error"] = "error"
    error_code = None
    response_id = None
    try:
        stream = await grok_serving.open_grok_source_stream(
            {"model": actual_model, "input": "Reply with only OK.", "stream": True, "store": False},
            public_model=model,
            required_owner=owner,
            require_confirmed_model=True,
        )
        try:
            completion = await grok_serving.collect_grok_source_completion(stream)
            outcome = "success" if completion.payload.get("status") == "completed" else "incomplete"
        finally:
            response_id = stream.usage_holder.response_id
            await stream.aclose()
    except ModelSourceForwardingError as exc:
        outcome = "error"
        error_code = _grok_probe_error_code(exc)
    if response_id is not None and not fullmatch(r"[A-Za-z0-9_-]{1,128}", response_id):
        response_id = None
    response.headers["Cache-Control"] = "no-store, private"
    return GrokProbeResponse(
        outcome=outcome,
        probe_id=probe_id,
        started_at=started_at,
        completed_at=utcnow(),
        public_model=model,
        actual_model=actual_model,
        billing=setup.billing,
        upstream_response_id=response_id,
        error_code=error_code,
    )


@router.delete("/{provider}/{account_key:path}", response_model=ProviderAccountDeleteResponse)
async def delete_provider_account(
    provider: str,
    account_key: str,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: ProviderAccountsContext = Depends(get_provider_accounts_context),
) -> ProviderAccountDeleteResponse:
    if not account_key.strip():
        raise DashboardBadRequestError(
            "Provider account deletion requires a non-empty account key",
            code="invalid_account_identity",
        )
    try:
        removed = await context.repository.delete(provider, account_key)
    except AccountProviderError as exc:
        raise _dashboard_error(exc) from exc
    AuditService.log_async(
        "provider_account_deleted",
        actor_ip=request.client.host if request.client else None,
        actor=AuditActor.from_principal(principal),
        target=AuditTarget("provider_account", _target_id(provider, account_key)),
        details={"provider": provider, "account_key": account_key, "removed": removed},
    )
    return ProviderAccountDeleteResponse(
        provider=provider,
        account_key=account_key,
        status="deleted" if removed else "absent",
        removed=removed,
    )


@router.post("/{provider}/{account_key:path}/state", response_model=ProviderAccountStateResponse)
async def set_provider_account_state(
    provider: str,
    account_key: str,
    payload: ProviderAccountStateRequest,
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
    context: ProviderAccountsContext = Depends(get_provider_accounts_context),
) -> ProviderAccountStateResponse:
    if not account_key.strip():
        raise DashboardBadRequestError(
            "Provider account state transitions require a non-empty account key",
            code="invalid_account_identity",
        )
    try:
        outcome = await context.repository.set_state(provider, account_key, payload.state)
    except AccountProviderError as exc:
        raise _dashboard_error(exc) from exc
    if outcome is None:
        raise DashboardNotFoundError("Provider account not found", code="provider_account_not_found")
    row = await context.repository.get(provider, account_key)
    if row is None:  # pragma: no cover - the repository commit precedes this read
        raise DashboardNotFoundError("Provider account not found", code="provider_account_not_found")
    AuditService.log_async(
        "provider_account_state_changed",
        actor_ip=request.client.host if request.client else None,
        actor=AuditActor.from_principal(principal),
        target=AuditTarget("provider_account", _target_id(provider, account_key)),
        details={
            "provider": provider,
            "account_key": account_key,
            "previous_state": outcome.current.value,
            "target_state": outcome.target.value,
        },
    )
    return ProviderAccountStateResponse(
        account=_view(context.repository, row),
        previous_state=outcome.current,
        changed=outcome.changed,
    )
