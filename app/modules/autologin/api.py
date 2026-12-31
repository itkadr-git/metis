from __future__ import annotations

from collections.abc import Awaitable
from typing import Any

from fastapi import APIRouter, Depends, Path, Query

from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_write_access,
    set_dashboard_error_format,
    validate_dashboard_session,
)
from app.core.exceptions import (
    DashboardBadRequestError,
    DashboardConflictError,
    DashboardNotFoundError,
    DashboardServiceUnavailableError,
    DashboardUpstreamError,
)
from app.db.models import AccountStatus
from app.dependencies import AccountsContext, get_accounts_context
from app.modules.autologin.local.client import LocalAutologinClient
from app.modules.autologin.relogin import load_metis_account_views
from app.modules.autologin.schemas import (
    AutologinAccount,
    AutologinAccountsResponse,
    AutologinClickInput,
    AutologinImportRequest,
    AutologinImportResponse,
    AutologinOkResponse,
    AutologinPhoneRequest,
    AutologinPhoneResponse,
    AutologinScreen,
    AutologinSmsControlRequest,
    AutologinSmsControlResponse,
    AutologinSmsLinksRequest,
    AutologinSmsLinksResponse,
    AutologinSmsRequest,
    AutologinSmsSettingsResponse,
    AutologinSmsSettingsUpdateRequest,
)
from app.modules.autologin.service import (
    AutologinClient,
    AutologinConfigurationError,
    AutologinTransportError,
    AutologinUpstreamError,
)

router = APIRouter(
    prefix="/api/autologin",
    tags=["dashboard"],
    dependencies=[Depends(validate_dashboard_session), Depends(set_dashboard_error_format)],
)


async def _call(operation: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    try:
        return await operation
    except AutologinConfigurationError as exc:
        raise DashboardServiceUnavailableError(
            "Autologin connector is not configured",
            code="autologin_not_configured",
        ) from exc
    except AutologinTransportError as exc:
        raise DashboardUpstreamError(str(exc), code="autologin_unavailable") from exc
    except AutologinUpstreamError as exc:
        if exc.status == 400:
            raise DashboardBadRequestError(exc.message, code="autologin_rejected") from exc
        if exc.status == 404:
            raise DashboardNotFoundError(exc.message, code="autologin_not_found") from exc
        if exc.status == 409:
            raise DashboardConflictError(exc.message, code="autologin_conflict") from exc
        raise DashboardUpstreamError(exc.message, code="autologin_upstream_error") from exc


def _strip_local_fields(row: dict[str, Any]) -> None:
    for key in (
        "emailRecoveryAccountId",
        "email_recovery_account_id",
        "poolStatus",
        "pool_status",
        "stopReason",
        "stop_reason",
    ):
        row.pop(key, None)


@router.get("", response_model=AutologinAccountsResponse)
async def list_autologin_accounts(
    _admin_access=Depends(require_dashboard_admin_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    result = await _call(client.request("GET", "/accounts"))
    if isinstance(client, LocalAutologinClient):
        accounts = await load_metis_account_views()
        client.attach_pool_recovery(result["accounts"], accounts)
        if result["accounts"] or accounts:
            result["pool_reauth_count"] = sum(account.status == AccountStatus.REAUTH_REQUIRED for account in accounts)
    else:
        # Only the local account registry can establish a pool action target.
        result.pop("poolReauthCount", None)
        result.pop("pool_reauth_count", None)
        for row in result.get("accounts", []):
            _strip_local_fields(row)
    return result


@router.post("/import", response_model=AutologinImportResponse)
async def import_autologin_accounts(
    payload: AutologinImportRequest,
    _admin_access=Depends(require_dashboard_admin_access),
    _write_access=Depends(require_dashboard_write_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    result = await _call(
        client.request(
            "POST",
            "/accounts/import",
            payload={**payload.model_dump(exclude={"sms_links"}), "onboard_codex_lb": True},
        )
    )
    if payload.sms_links and payload.sms_links.strip():
        links = await _call(client.request("POST", "/sms/links", payload={"text": payload.sms_links}))
        result["sms_links_added"] = links.get("added", 0)
    return result


@router.post("/sms-links", response_model=AutologinSmsLinksResponse)
async def add_autologin_sms_links(
    payload: AutologinSmsLinksRequest,
    _admin_access=Depends(require_dashboard_admin_access),
    _write_access=Depends(require_dashboard_write_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    result = await _call(client.request("POST", "/sms/links", payload={"text": payload.text}))
    return {"added": result.get("added", 0), "found": result.get("found", 0)}


@router.post("/{n}/sms-control", response_model=AutologinSmsControlResponse)
async def control_autologin_sms(
    payload: AutologinSmsControlRequest,
    n: int = Path(ge=1),
    _admin_access=Depends(require_dashboard_admin_access),
    _write_access=Depends(require_dashboard_write_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    return await _call(
        client.request(
            "POST",
            "/sms/control",
            payload={"n": n, "action": payload.action},
        )
    )


@router.get("/settings", response_model=AutologinSmsSettingsResponse)
async def get_autologin_sms_settings(
    _admin_access=Depends(require_dashboard_admin_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    return await _call(client.request("GET", "/sms/settings"))


@router.put("/settings", response_model=AutologinSmsSettingsResponse)
async def update_autologin_sms_settings(
    payload: AutologinSmsSettingsUpdateRequest,
    _admin_access=Depends(require_dashboard_admin_access),
    _write_access=Depends(require_dashboard_write_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    return await _call(
        client.request(
            "PUT",
            "/sms/settings",
            payload=payload.model_dump(exclude_none=True),
        )
    )


@router.get("/{n}/screen", response_model=AutologinScreen)
async def get_autologin_screen(
    n: int = Path(ge=1),
    w: int = Query(default=960, ge=480, le=1280),
    _admin_access=Depends(require_dashboard_admin_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    return await _call(client.request("GET", f"/accounts/{n}/screen", query={"w": w}))


@router.delete("/{n}", response_model=AutologinOkResponse)
async def delete_autologin_account(
    n: int = Path(ge=1),
    _admin_access=Depends(require_dashboard_admin_access),
    _write_access=Depends(require_dashboard_write_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
    context: AccountsContext = Depends(get_accounts_context),
) -> dict[str, Any]:
    if isinstance(client, LocalAutologinClient):
        await _call(client.delete(n, context.service))
    else:
        await _call(client.request("DELETE", f"/accounts/{n}"))
    return {"ok": True}


@router.post("/{n}/retry", response_model=AutologinAccount)
async def retry_autologin(
    n: int = Path(ge=1),
    _admin_access=Depends(require_dashboard_admin_access),
    _write_access=Depends(require_dashboard_write_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    return await _call(client.request("POST", f"/accounts/{n}/autologin"))


@router.post("/{n}/cancel", response_model=AutologinAccount)
async def cancel_autologin(
    n: int = Path(ge=1),
    _admin_access=Depends(require_dashboard_admin_access),
    _write_access=Depends(require_dashboard_write_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    return await _call(client.request("POST", f"/accounts/{n}/autologin/cancel"))


@router.post("/{n}/phone", response_model=AutologinPhoneResponse)
async def set_autologin_phone(
    payload: AutologinPhoneRequest,
    n: int = Path(ge=1),
    replacement: bool = False,
    _admin_access=Depends(require_dashboard_admin_access),
    _write_access=Depends(require_dashboard_write_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    action = "phone_replace" if replacement else "phone"
    return await _call(
        client.request(
            "POST",
            f"/accounts/{n}/{action}",
            payload=payload.model_dump(by_alias=True, exclude_none=True),
        )
    )


@router.post("/{n}/phone/clear", response_model=AutologinOkResponse)
async def clear_autologin_phone(
    n: int = Path(ge=1),
    _admin_access=Depends(require_dashboard_admin_access),
    _write_access=Depends(require_dashboard_write_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    return await _call(client.request("POST", f"/accounts/{n}/phone_clear"))


@router.post("/{n}/sms", response_model=AutologinOkResponse)
async def set_autologin_sms(
    payload: AutologinSmsRequest,
    n: int = Path(ge=1),
    _admin_access=Depends(require_dashboard_admin_access),
    _write_access=Depends(require_dashboard_write_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    return await _call(
        client.request(
            "POST",
            f"/accounts/{n}/sms_code",
            payload=payload.model_dump(by_alias=True),
        )
    )


@router.post("/{n}/reload", response_model=AutologinOkResponse)
async def reload_autologin(
    n: int = Path(ge=1),
    _admin_access=Depends(require_dashboard_admin_access),
    _write_access=Depends(require_dashboard_write_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    return await _call(client.request("POST", f"/accounts/{n}/reload"))


@router.post("/{n}/back", response_model=AutologinOkResponse)
async def back_autologin(
    n: int = Path(ge=1),
    _admin_access=Depends(require_dashboard_admin_access),
    _write_access=Depends(require_dashboard_write_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    return await _call(client.request("POST", f"/accounts/{n}/back"))


@router.post("/{n}/input", response_model=AutologinOkResponse)
async def click_autologin(
    payload: AutologinClickInput,
    n: int = Path(ge=1),
    _admin_access=Depends(require_dashboard_admin_access),
    _write_access=Depends(require_dashboard_write_access),
    client: AutologinClient = Depends(AutologinClient.from_settings),
) -> dict[str, Any]:
    return await _call(client.request("POST", f"/accounts/{n}/input", payload={"input": payload.model_dump()}))
