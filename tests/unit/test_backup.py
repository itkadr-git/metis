"""Unit coverage for the offline account/settings backup-restore service.

Everything runs against the isolated per-session test database (see
``tests/conftest.py``): no production database, no API surface, no network.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, select

from app.core.config.key_fingerprint import compute_encryption_key_fingerprint
from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.core.utils.time import utcnow
from app.db.models import Account, AccountStatus, DashboardSettings, ProxyPool
from app.db.session import SessionLocal
from app.modules.accounts.repository import AccountsRepository
from app.modules.backup import (
    BACKUP_SCHEMA_NAME,
    BackupKeyMismatchError,
    BackupRestoreError,
    BackupService,
    BackupValidationError,
    decode_backup_document,
    encode_backup_document,
    serialize_backup_document,
)
from app.modules.backup.codec import _ACCOUNT_BACKUP_COLUMNS, _settings_backup_columns
from app.modules.settings.repository import SettingsRepository

pytestmark = pytest.mark.unit

_SETTINGS_ROW_ID = 1


def _make_account(
    account_id: str = "acc-1",
    *,
    email: str = "a@example.io",
    chatgpt_account_id: str | None = "cg-1",
    encryptor: TokenEncryptor | None = None,
    **overrides: Any,
) -> Account:
    encryptor = encryptor or TokenEncryptor()
    values: dict[str, Any] = {
        "id": account_id,
        "chatgpt_account_id": chatgpt_account_id,
        "chatgpt_user_id": f"user-{account_id}",
        "codex_installation_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"backup-test:{account_id}")),
        "email": email,
        "alias": f"Alias {account_id}",
        "subscription_expires_on": date(2027, 3, 4),
        "seller_url": f"https://seller.example/{account_id}",
        "workspace_id": "ws-1",
        "workspace_label": "WS One",
        "seat_type": "seat",
        "plan_type": "pro",
        "routing_policy": "normal",
        "access_token_encrypted": encryptor.encrypt(f"access-{account_id}"),
        "refresh_token_encrypted": encryptor.encrypt(f"refresh-{account_id}"),
        "id_token_encrypted": encryptor.encrypt(f"id-{account_id}"),
        "last_refresh": datetime(2026, 12, 1, 10, 30, 0),
        "status": AccountStatus.ACTIVE,
        "deactivation_reason": None,
        "limit_warmup_enabled": True,
        "security_work_authorized": False,
    }
    values.update(overrides)
    return Account(**values)


async def _insert_accounts(*accounts: Account) -> None:
    async with SessionLocal() as session:
        repo = AccountsRepository(session)
        for account in accounts:
            await repo.upsert_account_slot(account)


async def _seed_settings(**overrides: Any) -> None:
    async with SessionLocal() as session:
        row = await SettingsRepository(session).get_or_create()
        for key, value in overrides.items():
            setattr(row, key, value)
        await session.commit()


async def _seed_pool(pool_id: str) -> None:
    async with SessionLocal() as session:
        session.add(ProxyPool(id=pool_id, name="Pool One"))
        await session.commit()


async def _accounts_snapshot() -> dict[str, dict[str, Any]]:
    async with SessionLocal() as session:
        rows = (await session.scalars(select(Account))).all()
        return {row.id: {key: getattr(row, key) for key in _ACCOUNT_BACKUP_COLUMNS} for row in rows}


async def _settings_snapshot() -> dict[str, Any] | None:
    async with SessionLocal() as session:
        row = await session.get(DashboardSettings, _SETTINGS_ROW_ID)
        if row is None:
            return None
        return {key: getattr(row, key) for key in _settings_backup_columns()}


async def _wipe_restorable_state() -> None:
    async with SessionLocal() as session:
        await session.execute(delete(Account))
        await session.execute(delete(DashboardSettings))
        await session.execute(delete(ProxyPool))
        await session.commit()


def _payload_document(accounts: list[Account], settings: DashboardSettings | None) -> bytes:
    document = encode_backup_document(
        accounts=accounts,
        settings=settings,
        encryption_key_fingerprint=compute_encryption_key_fingerprint(),
    )
    return serialize_backup_document(document)


async def _get_account_row(account_id: str) -> Account:
    async with SessionLocal() as session:
        row = await session.get(Account, account_id)
        assert row is not None
        return row


async def _account_count() -> int:
    async with SessionLocal() as session:
        return len((await session.scalars(select(Account))).all())


# ---------------------------------------------------------------------------
# Export


async def test_backup_round_trip_restores_accounts_and_settings(db_setup) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    await _insert_accounts(
        _make_account("acc-1", encryptor=encryptor),
        _make_account(
            "acc-2",
            email="b@example.io",
            chatgpt_account_id=None,
            workspace_id=None,
            workspace_label=None,
            status=AccountStatus.PAUSED,
            deactivation_reason="operator pause",
            encryptor=encryptor,
        ),
    )
    await _seed_settings(
        sticky_threads_enabled=False,
        dashboard_session_ttl_seconds=12345,
        request_log_retention_days=7,
        weekly_pace_working_days="1,2,3",
        limit_warmup_prompt="Ping.",
        telemetry_consent="granted",
    )
    accounts_before = await _accounts_snapshot()
    settings_before = await _settings_snapshot()
    assert settings_before is not None

    raw = await BackupService().create_backup()
    await _wipe_restorable_state()

    result = await BackupService().restore_backup(raw)

    assert sorted(result.accounts_created) == ["acc-1", "acc-2"]
    assert result.accounts_updated == []
    assert result.settings_restored is True
    assert await _accounts_snapshot() == accounts_before
    assert await _settings_snapshot() == settings_before


async def test_backup_payload_preserves_ciphertext_without_plaintext(db_setup) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    await _insert_accounts(_make_account("acc-1", encryptor=encryptor))

    raw = await BackupService().create_backup()
    text = raw.decode("utf-8")
    assert "access-acc-1" not in text
    assert "refresh-acc-1" not in text

    decoded = decode_backup_document(raw)
    assert decoded.manifest.account_count == 1
    row = await _get_account_row("acc-1")
    assert decoded.accounts[0]["access_token_encrypted"] == row.access_token_encrypted
    assert decoded.accounts[0]["refresh_token_encrypted"] == row.refresh_token_encrypted

    document = json.loads(text)
    for field in ("access_token_encrypted", "refresh_token_encrypted", "id_token_encrypted"):
        wrapper = document["accounts"][0][field]
        assert wrapper["enc"] == "base64"
        assert isinstance(wrapper["data"], str) and wrapper["data"]


async def test_backup_excludes_pending_deletion_accounts(db_setup) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    await _insert_accounts(
        _make_account("acc-keep", encryptor=encryptor),
        _make_account("acc-gone", encryptor=encryptor, delete_requested_at=utcnow()),
    )

    raw = await BackupService().create_backup()

    decoded = decode_backup_document(raw)
    assert [item["id"] for item in decoded.accounts] == ["acc-keep"]


# ---------------------------------------------------------------------------
# Decode validation (pure, fail-closed)


def _valid_empty_document() -> dict[str, Any]:
    return {
        "schema": BACKUP_SCHEMA_NAME,
        "version": 1,
        "manifest": {
            "created_at": "2026-01-01T00:00:00+00:00",
            "counts": {"accounts": 0, "settings": 0},
            "encryption_key_fingerprint": None,
        },
        "accounts": [],
        "settings": None,
    }


def test_decode_rejects_count_mismatch_unknown_version_and_unknown_fields() -> None:
    mismatched = _valid_empty_document()
    mismatched["manifest"]["counts"]["accounts"] = 1
    with pytest.raises(BackupValidationError):
        decode_backup_document(serialize_backup_document(mismatched))

    wrong_version = _valid_empty_document()
    wrong_version["version"] = 2
    with pytest.raises(BackupValidationError):
        decode_backup_document(serialize_backup_document(wrong_version))

    unknown_field = _valid_empty_document()
    unknown_field["accounts"] = [
        {
            "id": "acc-1",
            "email": "a@example.io",
            "plan_type": "pro",
            "routing_policy": "normal",
            "access_token_encrypted": {"enc": "base64", "data": "Y2lwaGVydGV4dA=="},
            "refresh_token_encrypted": {"enc": "base64", "data": "Y2lwaGVydGV4dA=="},
            "id_token_encrypted": {"enc": "base64", "data": "Y2lwaGVydGV4dA=="},
            "codex_installation_id": "00000000-0000-0000-0000-000000000001",
            "last_refresh": "2026-12-01T10:30:00",
            "status": "active",
            "limit_warmup_enabled": False,
            "security_work_authorized": False,
            "unexpected_column": "x",
        }
    ]
    unknown_field["manifest"]["counts"]["accounts"] = 1
    with pytest.raises(BackupValidationError) as excinfo:
        decode_backup_document(serialize_backup_document(unknown_field))
    assert "unexpected_column" in str(excinfo.value)


def test_decode_rejects_missing_required_field_and_bad_status() -> None:
    base = _valid_empty_document()

    missing_email = dict(base)
    missing_email["manifest"] = {**base["manifest"], "counts": {"accounts": 1, "settings": 0}}
    account: dict[str, Any] = {
        "id": "acc-1",
        "plan_type": "pro",
        "routing_policy": "normal",
        "access_token_encrypted": {"enc": "base64", "data": "Y2lwaGVydGV4dA=="},
        "refresh_token_encrypted": {"enc": "base64", "data": "Y2lwaGVydGV4dA=="},
        "id_token_encrypted": {"enc": "base64", "data": "Y2lwaGVydGV4dA=="},
        "codex_installation_id": "00000000-0000-0000-0000-000000000001",
        "last_refresh": "2026-12-01T10:30:00",
        "status": "active",
        "limit_warmup_enabled": False,
        "security_work_authorized": False,
    }
    missing_email["accounts"] = [account]
    with pytest.raises(BackupValidationError) as excinfo:
        decode_backup_document(serialize_backup_document(missing_email))
    assert "email" in str(excinfo.value)

    bad_status = dict(base)
    bad_status["manifest"] = {**base["manifest"], "counts": {"accounts": 1, "settings": 0}}
    bad_status["accounts"] = [{**account, "email": "a@example.io", "status": "not-a-status"}]
    with pytest.raises(BackupValidationError):
        decode_backup_document(serialize_backup_document(bad_status))


def test_decode_rejects_plaintext_credentials() -> None:
    document = _valid_empty_document()
    document["manifest"] = {**document["manifest"], "counts": {"accounts": 1, "settings": 0}}
    document["accounts"] = [
        {
            "id": "acc-1",
            "email": "a@example.io",
            "plan_type": "pro",
            "routing_policy": "normal",
            "access_token_encrypted": "sk-live-plaintext-token",
            "refresh_token_encrypted": {"enc": "base64", "data": "Y2lwaGVydGV4dA=="},
            "id_token_encrypted": {"enc": "base64", "data": "Y2lwaGVydGV4dA=="},
            "codex_installation_id": "00000000-0000-0000-0000-000000000001",
            "last_refresh": "2026-12-01T10:30:00",
            "status": "active",
            "limit_warmup_enabled": False,
            "security_work_authorized": False,
        }
    ]
    with pytest.raises(BackupValidationError) as excinfo:
        decode_backup_document(serialize_backup_document(document))
    assert "plaintext" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Restore admission


async def test_restore_rejects_oversized_and_overcount_payloads_before_writes(db_setup) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    await _insert_accounts(_make_account("acc-1", encryptor=encryptor))
    raw = await BackupService().create_backup()
    count_before = await _account_count()

    assert isinstance(raw, bytes)
    with pytest.raises(BackupValidationError):
        await BackupService(max_payload_bytes=len(raw) - 1).restore_backup(raw)
    with pytest.raises(BackupValidationError):
        await BackupService(max_accounts=0).restore_backup(raw)
    assert await _account_count() == count_before


async def test_restore_refuses_key_fingerprint_mismatch_before_writes(db_setup, monkeypatch) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    await _insert_accounts(_make_account("acc-1", encryptor=encryptor))
    raw = await BackupService().create_backup()

    other_key = Path(get_settings().encryption_key_file).parent / "other-encryption.key"
    monkeypatch.setenv("CODEX_LB_ENCRYPTION_KEY_FILE", str(other_key))
    get_settings.cache_clear()
    try:
        with pytest.raises(BackupKeyMismatchError):
            await BackupService().restore_backup(raw)
    finally:
        other_key.unlink(missing_ok=True)
        get_settings.cache_clear()
    assert await _account_count() == 1


async def test_restore_validates_whole_payload_before_writing(db_setup) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    keep = _make_account("acc-keep", encryptor=encryptor)
    await _insert_accounts(keep)
    accounts_before = await _accounts_snapshot()

    broken = _make_account("acc-broken", encryptor=encryptor, status="not-a-status")
    raw = _payload_document([keep, broken], settings=None)

    with pytest.raises(BackupValidationError):
        await BackupService().restore_backup(raw)

    assert await _accounts_snapshot() == accounts_before


# ---------------------------------------------------------------------------
# Restore identity handling


async def test_restore_updates_same_id_row_in_place(db_setup) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    existing = _make_account("acc-1", encryptor=encryptor)
    existing.access_token_encrypted = encryptor.encrypt("old-access")
    existing.alias = "Old alias"
    await _insert_accounts(existing)

    restored_copy = _make_account("acc-1", encryptor=encryptor)
    restored_copy.routing_policy = "preserve"
    restored_copy.status = AccountStatus.PAUSED
    restored_copy.deactivation_reason = "restored paused"
    raw = _payload_document([restored_copy], settings=None)

    result = await BackupService().restore_backup(raw)

    assert result.accounts_updated == ["acc-1"]
    assert result.accounts_created == []
    assert await _account_count() == 1
    row = await _get_account_row("acc-1")
    assert row.access_token_encrypted == restored_copy.access_token_encrypted
    assert row.routing_policy == "preserve"
    assert row.status == AccountStatus.PAUSED
    assert row.alias == "Alias acc-1"


async def test_restore_merges_duplicate_identity_through_slot_upsert(db_setup) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    existing = _make_account("acc-existing", encryptor=encryptor)
    existing.access_token_encrypted = encryptor.encrypt("old-access")
    existing.alias = "Old alias"
    await _insert_accounts(existing)

    payload_account = _make_account("acc-new", encryptor=encryptor)
    payload_account.access_token_encrypted = encryptor.encrypt("new-access")
    payload_account.alias = "New alias"
    raw = _payload_document([payload_account], settings=None)

    result = await BackupService().restore_backup(raw)

    assert result.account_id_resolutions == {"acc-new": "acc-existing"}
    assert result.accounts_updated == ["acc-existing"]
    assert result.accounts_created == []
    assert await _account_count() == 1
    row = await _get_account_row("acc-existing")
    assert row.access_token_encrypted == payload_account.access_token_encrypted
    assert row.alias == "New alias"


async def test_restore_never_resurrects_deletion_markers_on_existing_row(db_setup) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    existing = _make_account("acc-1", encryptor=encryptor, delete_requested_at=utcnow())
    await _insert_accounts(existing)

    raw = _payload_document([_make_account("acc-1", encryptor=encryptor)], settings=None)
    result = await BackupService().restore_backup(raw)

    assert result.accounts_updated == ["acc-1"]
    row = await _get_account_row("acc-1")
    assert row.delete_requested_at is None
    assert row.delete_history_requested is False


# ---------------------------------------------------------------------------
# Transactional rollback


async def test_restore_failure_rolls_back_accounts_to_pre_state(db_setup, monkeypatch) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    existing = _make_account("acc-keep", encryptor=encryptor)
    existing.access_token_encrypted = encryptor.encrypt("old-access")
    existing.alias = "Keep"
    await _insert_accounts(existing)
    await _seed_settings(sticky_threads_enabled=False)
    accounts_before = await _accounts_snapshot()
    settings_before = await _settings_snapshot()

    raw = _payload_document(
        [
            _make_account("acc-keep", encryptor=encryptor),
            _make_account("acc-new-1", email="n1@example.io", chatgpt_account_id="cg-n1", encryptor=encryptor),
            _make_account("acc-new-2", email="n2@example.io", chatgpt_account_id="cg-n2", encryptor=encryptor),
        ],
        settings=None,
    )

    original_upsert = AccountsRepository.upsert_account_slot

    async def failing_upsert(self: AccountsRepository, account: Account, **kwargs: Any) -> Account:
        if account.id == "acc-new-2":
            raise RuntimeError("injected apply failure")
        return await original_upsert(self, account, **kwargs)

    monkeypatch.setattr(AccountsRepository, "upsert_account_slot", failing_upsert)

    with pytest.raises(BackupRestoreError) as excinfo:
        await BackupService().restore_backup(raw)

    assert "rolled back" in str(excinfo.value)
    assert await _accounts_snapshot() == accounts_before
    assert await _settings_snapshot() == settings_before


async def test_restore_failure_rolls_back_settings_to_pre_state(db_setup, monkeypatch) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    await _insert_accounts(_make_account("acc-1", encryptor=encryptor))
    await _seed_settings(sticky_threads_enabled=False, dashboard_session_ttl_seconds=12345)
    accounts_before = await _accounts_snapshot()
    settings_before = await _settings_snapshot()

    settings_copy = await _seeded_settings_row()
    settings_copy.sticky_threads_enabled = True
    settings_copy.dashboard_session_ttl_seconds = 999
    raw = _payload_document(
        [_make_account("acc-new-1", email="n1@example.io", chatgpt_account_id="cg-n1", encryptor=encryptor)],
        settings=settings_copy,
    )

    async def failing_verify(self: BackupService, document: Any, resolutions: Any, settings_restored: bool) -> None:
        raise BackupRestoreError("injected verification failure")

    monkeypatch.setattr(BackupService, "_verify_restore", failing_verify)

    with pytest.raises(BackupRestoreError):
        await BackupService().restore_backup(raw)

    assert await _accounts_snapshot() == accounts_before
    assert await _settings_snapshot() == settings_before


async def _seeded_settings_row() -> DashboardSettings:
    async with SessionLocal() as session:
        row = await SettingsRepository(session).get_or_create()
        await session.refresh(row)
        return row


# ---------------------------------------------------------------------------
# Settings references


async def test_restore_clears_dangling_settings_references_and_reports_them(db_setup) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    await _seed_pool("pool-keep")
    await _seed_settings(
        sticky_threads_enabled=False,
        upstream_proxy_default_pool_id="pool-keep",
        single_account_id="acc-1",
    )
    payload_account = _make_account("acc-1", encryptor=encryptor)
    async with SessionLocal() as session:
        settings_row = await session.get(DashboardSettings, _SETTINGS_ROW_ID)
        assert settings_row is not None
        document_bytes = encode_backup_document(
            accounts=[payload_account],
            settings=settings_row,
            encryption_key_fingerprint=compute_encryption_key_fingerprint(),
        )
    raw = serialize_backup_document(document_bytes)

    # Target state: the referenced pool row is gone and there are no accounts.
    await _wipe_restorable_state()

    result = await BackupService().restore_backup(raw)

    assert result.cleared_settings_references == ["upstream_proxy_default_pool_id"]
    assert result.accounts_created == ["acc-1"]
    assert result.settings_restored is True
    restored = await _settings_snapshot()
    assert restored is not None
    assert restored["upstream_proxy_default_pool_id"] is None
    # single_account_id points at a restored payload account: preserved.
    assert restored["single_account_id"] == "acc-1"


async def test_restore_settings_only_backup(db_setup) -> None:
    del db_setup
    await _seed_settings(sticky_threads_enabled=False, limit_warmup_enabled=True)
    raw = await BackupService().create_backup()
    await _wipe_restorable_state()

    result = await BackupService().restore_backup(raw)

    assert result.settings_restored is True
    assert result.accounts_created == []
    row_snapshot = await _settings_snapshot()
    assert row_snapshot is not None
    assert row_snapshot["sticky_threads_enabled"] is False
    assert row_snapshot["limit_warmup_enabled"] is True
