"""Operator-facing dashboard HTTP surface for the offline backup service.

Wires the existing offline ``BackupService`` into two preset-admin dashboard
routes: a JSON backup download and a bounded JSON restore. The payload
carries credential ciphertext and sensitive settings columns, so both routes
require the dashboard session, preset-admin access (enforced at router
inclusion), dashboard admin access and dashboard write access.

The export is served as an ``application/json`` attachment with a generated
safe filename under ``no-store`` caching semantics, mirroring the account
auth export. The restore route reads its body under the codec's byte bound,
maps codec/service errors onto safe dashboard envelopes that never carry
exception internals or payload fragments, invalidates the settings,
account-selection and upstream-route caches through the shared invalidation
mechanisms, and writes audit events whose details carry identity and counts
only. No route logs payload contents or credential material; route errors
chain the backup exception for server-side logs while answering fixed
messages.
"""

from __future__ import annotations

import json
import logging
from contextlib import AsyncExitStack
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.core.audit.service import AuditService
from app.core.audit.types import AuditActor, AuditDetailValue, AuditTarget
from app.core.auth.dashboard_access import DashboardPrincipal
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_write_access,
    set_dashboard_error_format,
    validate_dashboard_session,
)
from app.core.config.settings_cache import get_settings_cache
from app.core.exceptions import AppError, DashboardBadRequestError, DashboardConflictError
from app.core.upstream_proxy.cache import get_upstream_route_cache
from app.modules.backup.codec import BACKUP_SCHEMA_NAME, DEFAULT_MAX_BACKUP_BYTES
from app.modules.backup.errors import (
    BackupError,
    BackupKeyMismatchError,
    BackupRestoreError,
    BackupRollbackError,
    BackupValidationError,
)
from app.modules.backup.schemas import BackupRestoreResponse
from app.modules.backup.service import BackupRestoreResult, BackupService
from app.modules.proxy.account_cache import get_account_selection_cache

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/backup",
    tags=["dashboard"],
    dependencies=[Depends(validate_dashboard_session), Depends(set_dashboard_error_format)],
)

EXPORT_AUDIT_ACTION = "account_backup_exported"
RESTORE_AUDIT_ACTION = "account_backup_restored"

# Fixed response messages: they carry no exception text, field path or payload
# fragment; the backup exception stays chained for server-side logs only.
_INVALID_PAYLOAD_MESSAGE = "Backup payload is invalid; nothing was applied"
_KEY_MISMATCH_MESSAGE = "Backup was produced with a different encryption key; nothing was applied"
_RESTORE_FAILED_MESSAGE = "Restore failed and every applied change was rolled back"
_ROLLBACK_FAILED_MESSAGE = "Restore and rollback failed. Inspect the database for partial changes before retrying."
_BACKUP_FAILED_MESSAGE = "Backup operation failed"
_PAYLOAD_TOO_LARGE_MESSAGE = "Backup payload exceeds the restore size bound"
_EXPORT_FILENAME_PREFIX = "metis-account-backup"

_RESTORE_OPENAPI_EXTRA = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "title": "BackupDocument",
                    "description": (
                        "A metis-account-backup version 1 document exactly as produced by GET /api/backup/export."
                    ),
                }
            }
        },
    },
}


async def _read_bounded_body(request: Request, *, max_bytes: int) -> bytes:
    """Read the restore body under ``max_bytes`` without building oversize objects.

    The ingress body-limit middleware already caps dashboard request bodies
    below this bound and answers 413 for them; enforcing the bound here keeps
    the route safe on its own.
    """
    declared_length = request.headers.get("content-length")
    if declared_length is not None and declared_length.isdigit() and int(declared_length) > max_bytes:
        raise HTTPException(status_code=413, detail=_PAYLOAD_TOO_LARGE_MESSAGE)
    received = 0
    chunks: list[bytes] = []
    async for chunk in request.stream():
        received += len(chunk)
        if received > max_bytes:
            raise HTTPException(status_code=413, detail=_PAYLOAD_TOO_LARGE_MESSAGE)
        chunks.append(chunk)
    return b"".join(chunks)


def _dashboard_backup_error(exc: BackupError) -> AppError:
    """Map one backup error onto its safe dashboard envelope.

    The backup error contract keeps credential material out of its messages,
    but its texts describe codec internals, so this surface answers fixed
    messages and decides only the status and stable error code.
    """
    if isinstance(exc, BackupKeyMismatchError):
        return DashboardConflictError(_KEY_MISMATCH_MESSAGE, code="backup_key_mismatch")
    if isinstance(exc, BackupValidationError):
        return DashboardBadRequestError(_INVALID_PAYLOAD_MESSAGE, code="backup_payload_invalid")
    if isinstance(exc, BackupRollbackError):
        return DashboardConflictError(_ROLLBACK_FAILED_MESSAGE, code="backup_rollback_failed")
    if isinstance(exc, BackupRestoreError):
        return DashboardConflictError(_RESTORE_FAILED_MESSAGE, code="backup_restore_failed")
    return DashboardBadRequestError(_BACKUP_FAILED_MESSAGE, code="backup_failed")


def _manifest_counts(payload: bytes) -> dict[str, int]:
    """Manifest counts for the export audit record; a parse failure omits counts.

    Reads only the manifest: the payload is our own export bytes and the
    counts let the audit trail state what left the instance without ever
    holding payload contents.
    """
    try:
        counts = json.loads(payload)["manifest"]["counts"]
    except (AttributeError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        return {}
    if not isinstance(counts, dict):
        return {}
    try:
        return {str(key): int(value) for key, value in counts.items()}
    except (TypeError, ValueError):
        return {}


async def _invalidate_restore_caches() -> None:
    """Invalidate the caches a restore can stale through the shared mechanisms.

    Restored account rows change account-selection inputs, the restored
    settings row changes settings readers, and that row also carries
    route-resolver inputs (``upstream_proxy_routing_enabled``,
    ``upstream_proxy_default_pool_id``) -- the same inputs the settings
    surface invalidates the upstream route cache for. Each drop fires its
    cross-replica invalidation bus bump before the response leaves.
    """
    # Attempt all three invalidations even when a backend is unavailable.
    async with AsyncExitStack() as invalidations:
        invalidations.push_async_callback(get_upstream_route_cache().invalidate)
        invalidations.callback(get_account_selection_cache().invalidate)
        invalidations.push_async_callback(get_settings_cache().invalidate)


def _restore_counts(result: BackupRestoreResult) -> dict[str, int]:
    return {
        "accounts_created": len(result.accounts_created),
        "accounts_updated": len(result.accounts_updated),
        "provider_accounts_created": len(result.provider_accounts_created),
        "provider_accounts_updated": len(result.provider_accounts_updated),
        "provider_activations_created": len(result.provider_activations_created),
        "provider_activations_updated": len(result.provider_activations_updated),
    }


@router.get("/export", response_class=Response)
async def export_backup(
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
) -> Response:
    """Download the backup document as a no-store attachment.

    The document holds credential ciphertext and sensitive settings columns,
    so it is only ever produced behind the preset-admin and write gates and
    is served with the cache posture of the other sensitive dashboard export.
    """
    try:
        payload = await BackupService().create_backup()
    except BackupError as exc:
        raise _dashboard_backup_error(exc) from exc
    filename = f"{_EXPORT_FILENAME_PREFIX}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    details: dict[str, AuditDetailValue] = {"schema": BACKUP_SCHEMA_NAME, **_manifest_counts(payload)}
    AuditService.log_async(
        EXPORT_AUDIT_ACTION,
        actor_ip=request.client.host if request.client else None,
        actor=AuditActor.from_principal(principal),
        target=AuditTarget("dashboard", "account-backup"),
        details=details,
    )
    return Response(
        content=payload,
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store, no-cache, must-revalidate, private",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@router.post("/restore", response_model=BackupRestoreResponse, openapi_extra=_RESTORE_OPENAPI_EXTRA)
async def restore_backup(
    request: Request,
    principal: DashboardPrincipal = Depends(require_dashboard_admin_access),
    _write_access: DashboardPrincipal = Depends(require_dashboard_write_access),
) -> BackupRestoreResponse:
    """Restore accounts, provider accounts, activations and settings from a backup.

    The body is the export document verbatim, read under the codec byte bound
    and validated wholesale before any write by the offline service. On
    success the settings, account-selection and upstream-route caches drop so
    no reader keeps pre-restore state, and the audit event records identity
    and counts only.
    """
    raw = await _read_bounded_body(request, max_bytes=DEFAULT_MAX_BACKUP_BYTES)
    try:
        result = await BackupService().restore_backup(raw)
    except BackupError as exc:
        if isinstance(exc, BackupRollbackError):
            try:
                await _invalidate_restore_caches()
            except Exception:
                logger.error("Failed to invalidate restore caches after incomplete rollback")
        raise _dashboard_backup_error(exc) from exc
    await _invalidate_restore_caches()
    counts = _restore_counts(result)
    details: dict[str, AuditDetailValue] = {
        **counts,
        "settings_restored": result.settings_restored,
        "cleared_settings_references": list(result.cleared_settings_references),
    }
    AuditService.log_async(
        RESTORE_AUDIT_ACTION,
        actor_ip=request.client.host if request.client else None,
        actor=AuditActor.from_principal(principal),
        target=AuditTarget("dashboard", "account-backup"),
        details=details,
    )
    return BackupRestoreResponse(
        accounts_created=counts["accounts_created"],
        accounts_updated=counts["accounts_updated"],
        provider_accounts_created=counts["provider_accounts_created"],
        provider_accounts_updated=counts["provider_accounts_updated"],
        settings_restored=result.settings_restored,
        cleared_settings_references=list(result.cleared_settings_references),
    )
