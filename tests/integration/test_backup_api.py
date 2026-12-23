"""Route-level coverage for the `/api/backup` operator surface.

Every test drives the real FastAPI routes over the shared test application:
export downloads and restores go through HTTP, store assertions read the real
database, and the safety assertions cover response bodies, captured
application logs, stored ciphertext columns, cache invalidation, and audit
rows.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_write_access,
)
from app.core.config.settings_cache import get_settings_cache
from app.core.exceptions import DashboardPermissionError
from app.core.ingress_limits import MAX_DECOMPRESSED_BODY_BYTES
from app.core.upstream_proxy.cache import get_upstream_route_cache
from app.db.models import Account, AccountStatus, AuditLog, DashboardSettings, ProviderAccount
from app.db.session import SessionLocal
from app.modules.accounts.api import require_preset_admin
from app.modules.backup import service as backup_service
from app.modules.proxy.account_cache import get_account_selection_cache

pytestmark = pytest.mark.integration

EXPORT_URL = "/api/backup/export"
RESTORE_URL = "/api/backup/restore"
EXPORT_AUDIT_ACTION = "account_backup_exported"
RESTORE_AUDIT_ACTION = "account_backup_restored"
ALL_BACKUP_AUDIT_ACTIONS = (EXPORT_AUDIT_ACTION, RESTORE_AUDIT_ACTION)
RESTORE_AUDIT_ACTIONS = (RESTORE_AUDIT_ACTION,)

RAW_ACCOUNT_ID = "acc_backup_roundtrip"
EMAIL = "backup-roundtrip@example.com"
PROVIDER_ACCOUNT_KEY = "acct-backup-1"
PROVIDER_SUBJECT = "sub-backup-1"
ACCESS_TOKEN = "backup-access-secret"
REFRESH_TOKEN = "backup-refresh-secret"
ID_TOKEN = "backup-id-secret"
PLAINTEXT_TOKENS = (ACCESS_TOKEN, REFRESH_TOKEN, ID_TOKEN)
INVALID_PAYLOAD_MESSAGE = "Backup payload is invalid; nothing was applied"
KEY_MISMATCH_MESSAGE = "Backup was produced with a different encryption key; nothing was applied"


def _encode_jwt(payload: Mapping[str, object]) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    body = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    return f"header.{body}.sig"


def _make_auth_json(account_id: str, email: str) -> dict[str, object]:
    id_payload = {
        "email": email,
        "chatgpt_account_id": account_id,
        "https://api.openai.com/auth": {"chatgpt_plan_type": "plus"},
    }
    access_payload = {
        "exp": 2_000_000_000,
        "https://api.openai.com/auth": {"chatgpt_account_id": account_id},
    }
    return {
        "tokens": {
            "idToken": _encode_jwt(id_payload),
            "accessToken": _encode_jwt(access_payload),
            "refreshToken": REFRESH_TOKEN,
            "accountId": account_id,
        },
    }


async def _import_account(client: AsyncClient) -> str:
    response = await client.post(
        "/api/accounts/import",
        files={
            "auth_json": (
                "auth.json",
                json.dumps(_make_auth_json(RAW_ACCOUNT_ID, EMAIL)),
                "application/json",
            ),
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["accountId"]


async def _onboard_provider_account(client: AsyncClient) -> None:
    response = await client.post(
        "/api/provider-accounts/onboard",
        json={
            "provider": "gemini",
            "accountKey": PROVIDER_ACCOUNT_KEY,
            "identitySubject": PROVIDER_SUBJECT,
            "email": "backup-provider@gmail.com",
            "displayName": "Backup provider account",
            "accessToken": ACCESS_TOKEN,
            "refreshToken": REFRESH_TOKEN,
            "idToken": ID_TOKEN,
        },
    )
    assert response.status_code == 200, response.text


async def _export_document(client: AsyncClient) -> dict[str, Any]:
    response = await client.get(EXPORT_URL)
    assert response.status_code == 200, response.text
    return response.json()


async def _account_snapshot(account_id: str) -> tuple[str | None, str, bytes | None]:
    async with SessionLocal() as session:
        row = await session.get(Account, account_id)
        assert row is not None
        return row.alias, row.status.value, row.access_token_encrypted


def _details(row: AuditLog) -> dict[str, object]:
    assert row.details is not None
    return json.loads(row.details)


async def _audit_rows(actions: tuple[str, ...]) -> list[AuditLog]:
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as session:
        result = await session.execute(select(AuditLog).where(AuditLog.action.in_(actions)).order_by(AuditLog.id))
        return list(result.scalars().all())


def _deny_admin():
    async def _raise() -> None:
        raise DashboardPermissionError("denied", code="permission_denied")

    return _raise


def _deny_write():
    async def _raise() -> None:
        raise DashboardPermissionError(
            "Read-only dashboard access cannot modify dashboard state",
            code="read_only_access",
        )

    return _raise


@pytest.mark.asyncio
async def test_export_serves_bounded_document_as_no_store_attachment(async_client: AsyncClient):
    account_id = await _import_account(async_client)
    await _onboard_provider_account(async_client)

    response = await async_client.get(EXPORT_URL)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store, no-cache, must-revalidate, private"
    assert response.headers["pragma"] == "no-cache"
    assert response.headers["expires"] == "0"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="')
    filename = disposition.split('filename="', 1)[1].removesuffix('"')
    assert re.fullmatch(r"metis-account-backup-\d{8}T\d{6}Z\.json", filename), disposition

    document = response.json()
    assert document["schema"] == "metis-account-backup"
    assert document["version"] == 1
    manifest = document["manifest"]
    assert manifest["counts"] == {
        "accounts": 1,
        "provider_accounts": 1,
        "provider_activations": 0,
        "settings": 1,
    }
    assert manifest["encryption_key_fingerprint"]

    assert [row["id"] for row in document["accounts"]] == [account_id]
    provider_row = document["provider_accounts"][0]
    assert (provider_row["provider_key"], provider_row["account_key"]) == ("gemini", PROVIDER_ACCOUNT_KEY)
    assert isinstance(document["settings"], dict) and document["settings"]

    async with SessionLocal() as session:
        account_row = await session.get(Account, account_id)
        provider_stored = await session.get(ProviderAccount, ("gemini", PROVIDER_ACCOUNT_KEY))
    assert account_row is not None and provider_stored is not None
    for wrapper, stored in (
        (document["accounts"][0]["access_token_encrypted"], account_row.access_token_encrypted),
        (document["accounts"][0]["refresh_token_encrypted"], account_row.refresh_token_encrypted),
        (provider_row["access_token_encrypted"], provider_stored.access_token_encrypted),
    ):
        assert stored is not None
        assert wrapper == {"enc": "base64", "data": base64.b64encode(stored).decode("ascii")}
    for token in PLAINTEXT_TOKENS:
        assert token not in response.text

    rows = await _audit_rows((EXPORT_AUDIT_ACTION,))
    assert len(rows) == 1
    assert rows[0].target_type == "dashboard"
    assert rows[0].target_id == "account-backup"
    assert _details(rows[0]) == {
        "schema": "metis-account-backup",
        "accounts": 1,
        "provider_accounts": 1,
        "provider_activations": 0,
        "settings": 1,
    }
    for token in PLAINTEXT_TOKENS:
        assert token not in (rows[0].details or "")


@pytest.mark.asyncio
async def test_restore_round_trip_restores_rows_and_invalidates_caches(async_client: AsyncClient):
    account_id = await _import_account(async_client)
    await _onboard_provider_account(async_client)
    document = await _export_document(async_client)
    exported_account = document["accounts"][0]
    exported_provider = document["provider_accounts"][0]
    exported_settings = document["settings"]

    async with SessionLocal() as session:
        row = await session.get(Account, account_id)
        assert row is not None
        row.alias = "drifted-alias"
        row.status = AccountStatus.PAUSED
        provider_row = await session.get(ProviderAccount, ("gemini", PROVIDER_ACCOUNT_KEY))
        assert provider_row is not None
        provider_row.display_name = "Drifted provider name"
        settings_row = await session.get(DashboardSettings, 1)
        assert settings_row is not None
        settings_row.show_reset_credit_badges = False
        await session.commit()

    # Warm the settings cache so the invalidation proof is meaningful. The
    # dashboard session validation already warmed this process cache before
    # the drift write, so drop it through the cache's own invalidate first;
    # after that only the restore route's invalidation can flip the warm
    # drifted value back to the restored one within the TTL.
    settings_cache = get_settings_cache()
    await settings_cache.invalidate()
    stale_settings = await settings_cache.get()
    assert stale_settings.show_reset_credit_badges is False
    selection_cache = get_account_selection_cache()
    generation_before = selection_cache.generation

    restored = await async_client.post(RESTORE_URL, json=document)
    assert restored.status_code == 200, restored.text
    assert restored.json() == {
        "status": "restored",
        "accountsCreated": 0,
        "accountsUpdated": 1,
        "providerAccountsCreated": 0,
        "providerAccountsUpdated": 1,
        "settingsRestored": True,
        "clearedSettingsReferences": [],
    }

    async with SessionLocal() as session:
        row = await session.get(Account, account_id)
        assert row is not None
        assert row.alias == exported_account["alias"]
        assert row.status == AccountStatus.ACTIVE
        provider_row = await session.get(ProviderAccount, ("gemini", PROVIDER_ACCOUNT_KEY))
        assert provider_row is not None
        assert provider_row.display_name == exported_provider["display_name"]
        settings_row = await session.get(DashboardSettings, 1)
        assert settings_row is not None
        assert settings_row.show_reset_credit_badges == exported_settings["show_reset_credit_badges"]

    # The route's invalidate is unconditional; account writes on the restore
    # path can add their own bumps, so assert advancement rather than exactly
    # one generation step.
    assert selection_cache.generation > generation_before
    fresh_settings = await settings_cache.get()
    assert fresh_settings.show_reset_credit_badges == exported_settings["show_reset_credit_badges"]

    rows = await _audit_rows(RESTORE_AUDIT_ACTIONS)
    assert len(rows) == 1
    assert rows[0].target_type == "dashboard"
    assert rows[0].target_id == "account-backup"
    assert _details(rows[0]) == {
        "accounts_created": 0,
        "accounts_updated": 1,
        "provider_accounts_created": 0,
        "provider_accounts_updated": 1,
        "provider_activations_created": 0,
        "provider_activations_updated": 0,
        "settings_restored": True,
        "cleared_settings_references": [],
    }
    for token in PLAINTEXT_TOKENS:
        assert token not in restored.text


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["compensated", "rollback_failed", "cache_failure"])
async def test_restore_reports_actual_rollback_outcome(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, outcome: str
) -> None:
    account_id = await _import_account(async_client)
    document = await _export_document(async_client)
    document["accounts"][0]["alias"] = "restored-alias"
    settings_cache = get_settings_cache()
    original_badges = (await settings_cache.get()).show_reset_credit_badges
    document["settings"]["show_reset_credit_badges"] = not original_badges
    before = await _account_snapshot(account_id)
    selection = get_account_selection_cache()
    route = get_upstream_route_cache()
    generations = selection.generation, route.generation
    observed_aliases: list[str | None] = []

    async def fail_verification(*args: Any, **kwargs: Any) -> None:
        observed_aliases.append((await _account_snapshot(account_id))[0])
        raise RuntimeError("verification-internal-detail")

    def fail_compensation(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("compensation-internal-detail")

    async def fail_cache_invalidation() -> None:
        raise RuntimeError("cache-internal-detail")

    monkeypatch.setattr(backup_service.BackupService, "_verify_restore", fail_verification)
    if outcome != "compensated":
        monkeypatch.setattr(backup_service, "_apply_account_snapshot", fail_compensation)
    if outcome == "cache_failure":
        monkeypatch.setattr(settings_cache, "invalidate", fail_cache_invalidation)
    result = await async_client.post(RESTORE_URL, json=document)
    assert observed_aliases == ["restored-alias"]
    assert result.status_code == 409
    assert await _audit_rows(RESTORE_AUDIT_ACTIONS) == []
    error = result.json()["error"]
    after = await _account_snapshot(account_id)
    if outcome == "compensated":
        assert after == before
        assert error["code"] == "backup_restore_failed"
        assert error["message"] == "Restore failed and every applied change was rolled back"
    else:
        assert after[0] == "restored-alias"
        assert error["code"] == "backup_rollback_failed"
        assert (
            error["message"] == "Restore and rollback failed. Inspect the database for partial changes before retrying."
        )
        assert selection.generation > generations[0] and route.generation > generations[1]
        if outcome == "cache_failure":
            assert "Failed to invalidate restore caches" in caplog.text
    async with SessionLocal() as db:
        persisted_badges = await db.scalar(select(DashboardSettings.show_reset_credit_badges))
    assert persisted_badges == (original_badges if outcome == "compensated" else not original_badges)
    if outcome != "cache_failure":
        assert (await settings_cache.get()).show_reset_credit_badges == persisted_badges
    for marker in (
        *PLAINTEXT_TOKENS,
        "internal-detail",
        "restored-alias",
        document["accounts"][0]["access_token_encrypted"]["data"],
    ):
        assert marker not in result.text and marker not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_history", [False, True])
async def test_failed_restore_preserves_pending_deletion(
    async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, delete_history: bool
) -> None:
    account_id = await _import_account(async_client)
    document = await _export_document(async_client)
    deleted = await async_client.delete(f"/api/accounts/{account_id}", params={"delete_history": delete_history})
    assert deleted.status_code == 200

    async def markers():
        async with SessionLocal() as db:
            row = await db.get(Account, account_id)
            assert row is not None
            return row.status, row.delete_requested_at, row.delete_history_requested

    before = await markers()
    assert before[0] == AccountStatus.DEACTIVATED and before[1] is not None and before[2] is delete_history
    applied = []

    async def fail_verification(*args: Any, **kwargs: Any) -> None:
        applied.append(await markers())
        raise RuntimeError("verification failed")

    monkeypatch.setattr(backup_service.BackupService, "_verify_restore", fail_verification)
    result = await async_client.post(RESTORE_URL, json=document)
    assert applied == [(AccountStatus.ACTIVE, None, False)]
    assert result.status_code == 409 and result.json()["error"]["code"] == "backup_restore_failed"
    assert await markers() == before
    assert (await _export_document(async_client))["accounts"] == []
    assert await _audit_rows(RESTORE_AUDIT_ACTIONS) == []


@pytest.mark.asyncio
async def test_restore_refuses_invalid_payloads_without_writing(async_client: AsyncClient):
    account_id = await _import_account(async_client)
    document = await _export_document(async_client)
    snapshot = await _account_snapshot(account_id)

    unknown_column = deepcopy(document)
    unknown_column["accounts"][0]["unexpected_column"] = "x"
    plaintext_credential = deepcopy(document)
    plaintext_credential["accounts"][0]["access_token_encrypted"] = "plaintext-secret"

    cases: tuple[tuple[str, bytes], ...] = (
        ("malformed json", b"{not json"),
        ("empty object", b"{}"),
        ("unknown column", json.dumps(unknown_column).encode()),
        ("plaintext credential", json.dumps(plaintext_credential).encode()),
    )
    for description, payload in cases:
        response = await async_client.post(
            RESTORE_URL,
            content=payload,
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 400, (description, response.text)
        body = response.json()
        assert body["error"]["code"] == "backup_payload_invalid", description
        assert body["error"]["message"] == INVALID_PAYLOAD_MESSAGE
        for token in PLAINTEXT_TOKENS:
            assert token not in response.text
        assert "plaintext-secret" not in response.text
        assert await _account_snapshot(account_id) == snapshot, description

    assert await _audit_rows(RESTORE_AUDIT_ACTIONS) == []


@pytest.mark.asyncio
async def test_restore_refuses_foreign_key_payload_without_writing(async_client: AsyncClient):
    account_id = await _import_account(async_client)
    document = await _export_document(async_client)
    snapshot = await _account_snapshot(account_id)
    document["manifest"]["encryption_key_fingerprint"] = "sha256:" + "0" * 64

    response = await async_client.post(RESTORE_URL, json=document)
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["error"]["code"] == "backup_key_mismatch"
    assert body["error"]["message"] == KEY_MISMATCH_MESSAGE
    for token in PLAINTEXT_TOKENS:
        assert token not in response.text
    assert await _account_snapshot(account_id) == snapshot
    assert await _audit_rows(RESTORE_AUDIT_ACTIONS) == []


@pytest.mark.asyncio
async def test_restore_refuses_oversized_payload_before_writing(async_client: AsyncClient):
    account_id = await _import_account(async_client)
    snapshot = await _account_snapshot(account_id)

    response = await async_client.post(
        RESTORE_URL,
        content=b"0" * (MAX_DECOMPRESSED_BODY_BYTES + 1),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413, response.text
    assert response.json()["error"]["code"] == "payload_too_large"
    assert await _account_snapshot(account_id) == snapshot
    assert await _audit_rows(ALL_BACKUP_AUDIT_ACTIONS) == []


@pytest.mark.asyncio
async def test_export_and_restore_require_admin_access(async_client: AsyncClient, app_instance: FastAPI):
    app_instance.dependency_overrides[require_dashboard_admin_access] = _deny_admin()
    try:
        export = await async_client.get(EXPORT_URL)
        restore = await async_client.post(RESTORE_URL, json={})
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_admin_access, None)
    assert export.status_code == 403, export.text
    assert export.json()["error"]["code"] == "permission_denied"
    assert restore.status_code == 403, restore.text
    assert restore.json()["error"]["code"] == "permission_denied"
    assert await _audit_rows(ALL_BACKUP_AUDIT_ACTIONS) == []


@pytest.mark.asyncio
async def test_export_and_restore_require_write_access(async_client: AsyncClient, app_instance: FastAPI):
    app_instance.dependency_overrides[require_dashboard_write_access] = _deny_write()
    try:
        export = await async_client.get(EXPORT_URL)
        restore = await async_client.post(RESTORE_URL, json={})
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_write_access, None)
    assert export.status_code == 403, export.text
    assert export.json()["error"]["code"] == "read_only_access"
    assert restore.status_code == 403, restore.text
    assert restore.json()["error"]["code"] == "read_only_access"
    assert await _audit_rows(ALL_BACKUP_AUDIT_ACTIONS) == []


@pytest.mark.asyncio
async def test_export_and_restore_require_preset_admin(async_client: AsyncClient, app_instance: FastAPI):
    app_instance.dependency_overrides[require_preset_admin] = _deny_admin()
    try:
        export = await async_client.get(EXPORT_URL)
        restore = await async_client.post(RESTORE_URL, json={})
    finally:
        app_instance.dependency_overrides.pop(require_preset_admin, None)
    assert export.status_code == 403, export.text
    assert export.json()["error"]["code"] == "permission_denied"
    assert restore.status_code == 403, restore.text
    assert await _audit_rows(ALL_BACKUP_AUDIT_ACTIONS) == []


@pytest.mark.asyncio
async def test_backup_surface_keeps_payload_and_credentials_out_of_logs_and_audit(
    async_client: AsyncClient,
    caplog,
):
    caplog.set_level(logging.DEBUG)
    account_id = await _import_account(async_client)
    await _onboard_provider_account(async_client)

    document = await _export_document(async_client)
    restore = await async_client.post(RESTORE_URL, json=document)
    assert restore.status_code == 200, restore.text

    async with SessionLocal() as session:
        account_row = await session.get(Account, account_id)
        provider_row = await session.get(ProviderAccount, ("gemini", PROVIDER_ACCOUNT_KEY))
    assert account_row is not None and provider_row is not None
    ciphertext_strings = [
        column.decode("ascii")
        for row in (account_row, provider_row)
        for column in (row.access_token_encrypted, row.refresh_token_encrypted, row.id_token_encrypted)
        if column is not None
    ]
    assert ciphertext_strings

    rows = await _audit_rows(ALL_BACKUP_AUDIT_ACTIONS)
    assert [row.action for row in rows] == [EXPORT_AUDIT_ACTION, RESTORE_AUDIT_ACTION]
    rendered_audit = "\n".join(f"{row.action} {row.target_type} {row.target_id} {row.details}" for row in rows)
    # The export body intentionally carries base64-wrapped ciphertext (it is
    # the download); the restore response, audit rows and logs must carry
    # neither plaintext tokens nor stored ciphertext.
    for token in PLAINTEXT_TOKENS:
        assert token not in restore.text
        assert token not in rendered_audit
        assert token not in caplog.text
    for ciphertext in ciphertext_strings:
        assert ciphertext not in restore.text
        assert ciphertext not in rendered_audit
        assert ciphertext not in caplog.text
