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
from sqlalchemy import delete, select, update

from app.core.config.key_fingerprint import compute_encryption_key_fingerprint
from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.core.utils.time import utcnow
from app.db.models import (
    Account,
    AccountStatus,
    DashboardSettings,
    ProviderAccount,
    ProviderAccountModelSync,
    ProviderActivation,
    ProxyPool,
)
from app.db.session import SessionLocal
from app.modules.account_providers.states import ProviderAccountState, ProviderActivationState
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
from app.modules.backup.codec import (
    _ACCOUNT_BACKUP_COLUMNS,
    _PROVIDER_ACCOUNT_BACKUP_COLUMNS,
    _PROVIDER_ACTIVATION_BACKUP_COLUMNS,
    _settings_backup_columns,
)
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


def _make_provider_account(
    provider_key: str = "openai_codex",
    account_key: str = "pa-1",
    *,
    encryptor: TokenEncryptor | None = None,
    **overrides: Any,
) -> ProviderAccount:
    encryptor = encryptor or TokenEncryptor()
    values: dict[str, Any] = {
        "provider_key": provider_key,
        "account_key": account_key,
        "email": f"{account_key}@provider.example",
        "display_name": f"Provider {account_key}",
        "identity_subject": f"subject-{account_key}",
        "state": ProviderAccountState.ACTIVE.value,
        "access_token_encrypted": encryptor.encrypt(f"pa-access-{account_key}"),
        "refresh_token_encrypted": encryptor.encrypt(f"pa-refresh-{account_key}"),
        "id_token_encrypted": encryptor.encrypt(f"pa-id-{account_key}"),
        "last_refresh": datetime(2026, 12, 15, 8, 0, 0),
    }
    values.update(overrides)
    return ProviderAccount(**values)


async def _insert_provider_accounts(*rows: ProviderAccount) -> None:
    async with SessionLocal() as session:
        for row in rows:
            await session.merge(row)
        await session.commit()


def _make_activation(
    provider_key: str = "antigravity",
    account_key: str = "pa-1",
    *,
    program: str = "antigravity_promo",
    state: str = ProviderActivationState.PENDING.value,
) -> ProviderActivation:
    return ProviderActivation(
        provider_key=provider_key,
        account_key=account_key,
        program=program,
        state=state,
    )


async def _insert_provider_activations(*rows: ProviderActivation) -> None:
    async with SessionLocal() as session:
        for row in rows:
            await session.merge(row)
        await session.commit()


async def _provider_activations_snapshot() -> dict[tuple[str, str, str], dict[str, Any]]:
    async with SessionLocal() as session:
        rows = (await session.scalars(select(ProviderActivation))).all()
        return {
            (row.provider_key, row.account_key, row.program): {
                key: getattr(row, key) for key in _PROVIDER_ACTIVATION_BACKUP_COLUMNS
            }
            for row in rows
        }


async def _provider_accounts_snapshot() -> dict[tuple[str, str], dict[str, Any]]:
    async with SessionLocal() as session:
        rows = (await session.scalars(select(ProviderAccount))).all()
        return {
            (row.provider_key, row.account_key): {key: getattr(row, key) for key in _PROVIDER_ACCOUNT_BACKUP_COLUMNS}
            for row in rows
        }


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
        await session.execute(delete(ProviderActivation))
        await session.execute(delete(ProviderAccount))
        await session.execute(delete(DashboardSettings))
        await session.execute(delete(ProxyPool))
        await session.commit()


def _payload_document(
    accounts: list[Account],
    settings: DashboardSettings | None,
    provider_accounts: list[ProviderAccount] | None = None,
    provider_activations: list[ProviderActivation] | None = None,
) -> bytes:
    document = encode_backup_document(
        accounts=accounts,
        settings=settings,
        provider_accounts=provider_accounts or [],
        provider_activations=provider_activations or [],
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
# Provider accounts


async def test_backup_round_trip_restores_provider_accounts(db_setup) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    await _insert_provider_accounts(
        _make_provider_account(
            "grok",
            "pa-1",
            encryptor=encryptor,
            access_expires_at=datetime(2027, 1, 2, 3, 4, 5),
            provider_project_id="project-backup",
        ),
        _make_provider_account(
            "gemini",
            "pa-2",
            encryptor=encryptor,
            email=None,
            display_name=None,
            identity_subject=None,
            id_token_encrypted=None,
            state=ProviderAccountState.PAUSED.value,
        ),
    )
    before = await _provider_accounts_snapshot()
    raw = await BackupService().create_backup()
    await _wipe_restorable_state()

    result = await BackupService().restore_backup(raw)

    assert sorted(result.provider_accounts_created) == [("gemini", "pa-2"), ("grok", "pa-1")]
    assert result.provider_accounts_updated == []
    assert await _provider_accounts_snapshot() == before
    assert decode_backup_document(raw).manifest.provider_account_count == 2


async def test_backup_round_trip_restores_a_null_refresh_provider_account(db_setup) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    await _insert_provider_accounts(
        # Profile-optional provider (cursor) stores a NULL refresh column.
        _make_provider_account("cursor", "pa-opt", encryptor=encryptor, refresh_token_encrypted=None),
        _make_provider_account("gemini", "pa-req", encryptor=encryptor),
    )
    before = await _provider_accounts_snapshot()
    assert before[("cursor", "pa-opt")]["refresh_token_encrypted"] is None
    assert before[("gemini", "pa-req")]["refresh_token_encrypted"] is not None

    raw = await BackupService().create_backup()
    await _wipe_restorable_state()

    result = await BackupService().restore_backup(raw)

    assert sorted(result.provider_accounts_created) == [("cursor", "pa-opt"), ("gemini", "pa-req")]
    assert await _provider_accounts_snapshot() == before


async def test_restore_accepts_a_hand_written_null_refresh_provider_row(db_setup) -> None:
    del db_setup
    document = encode_backup_document(
        accounts=[],
        settings=None,
        provider_accounts=[_make_provider_account("cursor", "pa-null", refresh_token_encrypted=None)],
        encryption_key_fingerprint=compute_encryption_key_fingerprint(),
    )
    wrapper = document["provider_accounts"][0]["refresh_token_encrypted"]
    assert wrapper is None  # a NULL column encodes as JSON null, not a wrapper object

    result = await BackupService().restore_backup(serialize_backup_document(document))

    assert result.provider_accounts_created == [("cursor", "pa-null")]
    row = (await _provider_accounts_snapshot())[("cursor", "pa-null")]
    assert row["refresh_token_encrypted"] is None
    assert row["access_token_encrypted"] is not None


async def test_backup_payload_preserves_provider_ciphertext_without_plaintext(db_setup) -> None:
    del db_setup
    await _insert_provider_accounts(_make_provider_account())

    raw = await BackupService().create_backup()
    text = raw.decode("utf-8")
    assert "pa-access-pa-1" not in text
    assert "pa-refresh-pa-1" not in text

    decoded = decode_backup_document(raw)
    row = decoded.provider_accounts[0]
    original = (await _provider_accounts_snapshot())[("openai_codex", "pa-1")]
    assert row["access_token_encrypted"] == original["access_token_encrypted"]
    document = json.loads(text)
    assert document["provider_accounts"][0]["access_token_encrypted"]["enc"] == "base64"


async def test_restore_updates_provider_identity_and_keeps_unlisted_rows(db_setup) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    existing = _make_provider_account("grok", "pa-1", encryptor=encryptor, state="reauth_required")
    keep = _make_provider_account("gemini", "pa-keep", encryptor=encryptor)
    await _insert_provider_accounts(existing, keep)
    keep_before = (await _provider_accounts_snapshot())[("gemini", "pa-keep")]
    restored = _make_provider_account("grok", "pa-1", encryptor=encryptor, state="active")
    added = _make_provider_account("grok", "pa-new", encryptor=encryptor)
    raw = _payload_document([], None, [restored, added])

    result = await BackupService().restore_backup(raw)

    assert result.provider_accounts_created == [("grok", "pa-new")]
    assert result.provider_accounts_updated == [("grok", "pa-1")]
    snapshot = await _provider_accounts_snapshot()
    assert snapshot[("grok", "pa-1")]["state"] == "active"
    assert snapshot[("grok", "pa-1")]["access_token_encrypted"] == restored.access_token_encrypted
    assert snapshot[("gemini", "pa-keep")] == keep_before


@pytest.mark.parametrize(
    ("change", "failure"),
    [
        ("identical", None),
        ("project", None),
        ("legacy", None),
        ("project", "verify"),
        ("access", None),
        ("access", "verify"),
        ("access", "new_attempt"),
        ("subject", None),
        ("subject", "verify"),
        ("subject", "new_attempt"),
        ("refresh_time", None),
        ("refresh_time", "verify"),
    ],
)
async def test_restore_project_catalog_evidence(db_setup, monkeypatch, change: str, failure: str | None) -> None:
    del db_setup
    account = _make_provider_account("gemini", "shared", provider_project_id="old")
    other = _make_provider_account("grok", "shared")
    unlisted = _make_provider_account("gemini", "unlisted", provider_project_id="old")
    await _insert_provider_accounts(account, other, unlisted)
    identity = (account.provider_key, account.account_key)
    stamp = account.last_refresh
    async with SessionLocal() as session:
        for row in (account, other, unlisted):
            session.add(
                ProviderAccountModelSync(
                    provider_key=row.provider_key,
                    account_key=row.account_key,
                    attempt_id="attempt",
                    attempted_at=stamp,
                    status="success",
                    last_success_at=stamp,
                    grant_refreshed_at=stamp,
                )
            )
        await session.commit()
    project = {"legacy": None, "project": "new"}.get(change, "old")
    access = TokenEncryptor().encrypt("replacement") if change == "access" else account.access_token_encrypted
    refreshed_at = datetime(2026, 12, 16, 8) if change == "refresh_time" else stamp
    replacement = _make_provider_account(
        *identity,
        provider_project_id=project,
        identity_subject="new-subject" if change == "subject" else account.identity_subject,
        access_token_encrypted=access,
        refresh_token_encrypted=account.refresh_token_encrypted,
        id_token_encrypted=account.id_token_encrypted,
        last_refresh=refreshed_at,
    )
    document = json.loads(_payload_document([], None, [replacement]))
    if change == "legacy":
        del document["provider_accounts"][0]["provider_project_id"]

    async def check(*, rolled_back: bool = False) -> None:
        async with SessionLocal() as session:
            restored = await session.get(ProviderAccount, identity)
            assert restored is not None
            assert restored.provider_project_id == ("old" if rolled_back else project)
            assert restored.identity_subject == (
                account.identity_subject if rolled_back else replacement.identity_subject
            )
            assert restored.last_refresh == (stamp if rolled_back else refreshed_at)
            assert restored.access_token_encrypted == (account.access_token_encrypted if rolled_back else access)
            for row in (account, other, unlisted):
                key = (row.provider_key, row.account_key)
                sync = await session.get(ProviderAccountModelSync, key)
                newer = key == identity and rolled_back and failure == "new_attempt"
                invalid = key == identity and (newer or (not rolled_back and change != "identical"))
                assert sync is not None and sync.attempt_id == ("new-attempt" if newer else "attempt")
                assert sync.status == ("superseded" if invalid else "success")
                assert sync.grant_refreshed_at == (None if invalid else stamp)
                assert sync.last_success_at == (None if invalid else stamp)

    service = BackupService()
    raw = json.dumps(document)
    if failure:

        async def fail_verify(*args: Any) -> None:
            await check()
            if failure == "new_attempt":
                async with SessionLocal() as session:
                    sync = await session.get(ProviderAccountModelSync, identity)
                    assert sync is not None
                    sync.attempt_id = "new-attempt"
                    sync.status = "success"
                    sync.grant_refreshed_at = refreshed_at
                    sync.last_success_at = refreshed_at
                    await session.commit()
            raise RuntimeError("injected verification failure")

        monkeypatch.setattr(service, "_verify_restore", fail_verify)
        with pytest.raises(BackupRestoreError, match="rolled back") as error:
            await service.restore_backup(raw)
        assert str(error.value.__cause__) == "injected verification failure"
        await check(rolled_back=True)
    else:
        await service.restore_backup(raw)
        await check()


async def test_restore_accepts_legacy_provider_row_without_credential_metadata(db_setup) -> None:
    del db_setup
    document = encode_backup_document(
        accounts=[],
        settings=None,
        provider_accounts=[_make_provider_account("grok", "legacy")],
        encryption_key_fingerprint=compute_encryption_key_fingerprint(),
    )
    document["provider_accounts"][0].pop("access_expires_at")
    document["provider_accounts"][0].pop("provider_project_id")

    result = await BackupService().restore_backup(serialize_backup_document(document))

    assert result.provider_accounts_created == [("grok", "legacy")]
    row = (await _provider_accounts_snapshot())[("grok", "legacy")]
    assert row["access_expires_at"] is None
    assert row["provider_project_id"] is None


async def test_decode_and_restore_accept_legacy_v1_without_provider_accounts(db_setup) -> None:
    del db_setup
    document = encode_backup_document(
        accounts=[],
        settings=None,
        encryption_key_fingerprint=compute_encryption_key_fingerprint(),
    )
    del document["provider_accounts"]
    del document["manifest"]["counts"]["provider_accounts"]
    raw = serialize_backup_document(document)

    decoded = decode_backup_document(raw)
    result = await BackupService().restore_backup(raw)

    assert decoded.provider_accounts == []
    assert decoded.manifest.provider_account_count == 0
    assert result.provider_accounts_created == []
    assert result.provider_accounts_updated == []


@pytest.mark.parametrize("remove", ["section", "count"])
def test_decode_requires_paired_provider_section_and_count(remove: str) -> None:
    document = encode_backup_document(accounts=[], settings=None, encryption_key_fingerprint=None)
    if remove == "section":
        del document["provider_accounts"]
    else:
        del document["manifest"]["counts"]["provider_accounts"]
    with pytest.raises(BackupValidationError):
        decode_backup_document(serialize_backup_document(document))


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("provider_key", "not_a_provider", "provider_key"),
        ("state", "hyperactive", "state"),
        ("account_key", "", "account_key"),
        ("access_token_encrypted", "plaintext-token", "plaintext"),
    ],
)
def test_decode_rejects_invalid_provider_accounts(field: str, value: Any, message: str) -> None:
    row = _make_provider_account()
    document = encode_backup_document(
        accounts=[], settings=None, provider_accounts=[row], encryption_key_fingerprint=None
    )
    document["provider_accounts"][0][field] = value
    with pytest.raises(BackupValidationError) as excinfo:
        decode_backup_document(serialize_backup_document(document))
    assert message in str(excinfo.value)


def test_decode_rejects_duplicate_provider_identity() -> None:
    row = _make_provider_account()
    document = encode_backup_document(
        accounts=[],
        settings=None,
        provider_accounts=[row, row],
        encryption_key_fingerprint=None,
    )
    with pytest.raises(BackupValidationError, match="duplicate provider account identity"):
        decode_backup_document(serialize_backup_document(document))


async def test_restore_refuses_provider_credentials_without_fingerprint(db_setup) -> None:
    del db_setup
    document = encode_backup_document(
        accounts=[],
        settings=None,
        provider_accounts=[_make_provider_account()],
        encryption_key_fingerprint=compute_encryption_key_fingerprint(),
    )
    document["manifest"]["encryption_key_fingerprint"] = None
    with pytest.raises(BackupKeyMismatchError):
        await BackupService().restore_backup(serialize_backup_document(document))
    assert await _provider_accounts_snapshot() == {}


async def test_restore_rejects_provider_overcount_before_writes(db_setup) -> None:
    del db_setup
    raw = _payload_document([], None, [_make_provider_account()])
    with pytest.raises(BackupValidationError):
        await BackupService(max_provider_accounts=0).restore_backup(raw)
    assert await _provider_accounts_snapshot() == {}


async def test_restore_failure_rolls_back_provider_accounts(db_setup, monkeypatch) -> None:
    del db_setup
    encryptor = TokenEncryptor()
    await _insert_provider_accounts(_make_provider_account("grok", "pa-keep", encryptor=encryptor, state="paused"))
    before = await _provider_accounts_snapshot()
    raw = _payload_document(
        [],
        None,
        [
            _make_provider_account("grok", "pa-keep", encryptor=encryptor, state="active"),
            _make_provider_account("grok", "pa-new-1", encryptor=encryptor),
            _make_provider_account("grok", "pa-new-2", encryptor=encryptor),
        ],
    )
    original = BackupService._restore_provider_account_row

    async def failing_restore(self: BackupService, item: dict[str, Any]):
        if item["account_key"] == "pa-new-2":
            raise RuntimeError("injected provider apply failure")
        return await original(self, item)

    monkeypatch.setattr(BackupService, "_restore_provider_account_row", failing_restore)
    with pytest.raises(BackupRestoreError, match="rolled back"):
        await BackupService().restore_backup(raw)
    assert await _provider_accounts_snapshot() == before


# ---------------------------------------------------------------------------
# Provider activation rows: durable records under the account identity


async def test_backup_round_trip_restores_provider_activations(db_setup) -> None:
    del db_setup
    await _insert_provider_accounts(
        _make_provider_account("antigravity", "pa-1"),
        _make_provider_account("antigravity", "pa-2"),
    )
    await _insert_provider_activations(
        _make_activation("antigravity", "pa-1", state=ProviderActivationState.ACTIVATED.value),
        _make_activation("antigravity", "pa-2", state=ProviderActivationState.FAILED.value),
    )
    before = await _provider_activations_snapshot()
    raw = await BackupService().create_backup()
    await _wipe_restorable_state()

    result = await BackupService().restore_backup(raw)

    assert sorted(result.provider_activations_created) == [
        ("antigravity", "pa-1", "antigravity_promo"),
        ("antigravity", "pa-2", "antigravity_promo"),
    ]
    assert result.provider_activations_updated == []
    assert await _provider_activations_snapshot() == before
    assert decode_backup_document(raw).manifest.provider_activation_count == 2


async def test_restore_updates_activation_triple_and_keeps_unlisted_rows(db_setup) -> None:
    del db_setup
    await _insert_provider_accounts(
        _make_provider_account("antigravity", "pa-1"),
        _make_provider_account("antigravity", "pa-keep"),
    )
    await _insert_provider_activations(
        _make_activation("antigravity", "pa-1", state=ProviderActivationState.PENDING.value),
        _make_activation("antigravity", "pa-keep", state=ProviderActivationState.REVOKED.value),
    )
    keep_before = (await _provider_activations_snapshot())[("antigravity", "pa-keep", "antigravity_promo")]
    raw = _payload_document(
        [],
        None,
        [
            _make_provider_account("antigravity", "pa-1"),
            _make_provider_account("antigravity", "pa-new"),
        ],
        [
            _make_activation("antigravity", "pa-1", state=ProviderActivationState.REVOKED.value),
            _make_activation("antigravity", "pa-new", state=ProviderActivationState.PENDING.value),
        ],
    )

    result = await BackupService().restore_backup(raw)

    assert result.provider_accounts_created == [("antigravity", "pa-new")]
    assert result.provider_activations_created == [("antigravity", "pa-new", "antigravity_promo")]
    assert result.provider_activations_updated == [("antigravity", "pa-1", "antigravity_promo")]
    snapshot = await _provider_activations_snapshot()
    assert snapshot[("antigravity", "pa-1", "antigravity_promo")]["state"] == "revoked"
    assert snapshot[("antigravity", "pa-keep", "antigravity_promo")] == keep_before


async def test_exported_activation_payload_carries_no_credential_fields(db_setup) -> None:
    del db_setup
    await _insert_provider_accounts(_make_provider_account("antigravity", "pa-1"))
    await _insert_provider_activations(_make_activation("antigravity", "pa-1"))

    raw = await BackupService().create_backup()

    document = json.loads(raw.decode("utf-8"))
    assert set(document["provider_activations"][0]) == set(_PROVIDER_ACTIVATION_BACKUP_COLUMNS)
    assert document["provider_activations"][0]["state"] == ProviderActivationState.PENDING.value
    for row in document["provider_activations"]:
        for value in row.values():
            assert not (isinstance(value, dict) and value.get("enc") == "base64")


async def test_decode_and_restore_accept_legacy_v1_without_provider_activations(db_setup) -> None:
    del db_setup
    document = encode_backup_document(
        accounts=[],
        settings=None,
        encryption_key_fingerprint=compute_encryption_key_fingerprint(),
    )
    del document["provider_activations"]
    del document["manifest"]["counts"]["provider_activations"]
    raw = serialize_backup_document(document)

    decoded = decode_backup_document(raw)
    result = await BackupService().restore_backup(raw)

    assert decoded.provider_activations == []
    assert decoded.manifest.provider_activation_count == 0
    assert result.provider_activations_created == []
    assert result.provider_activations_updated == []


@pytest.mark.parametrize("remove", ["section", "count"])
def test_decode_requires_paired_activation_section_and_count(remove: str) -> None:
    document = encode_backup_document(accounts=[], settings=None, encryption_key_fingerprint=None)
    if remove == "section":
        del document["provider_activations"]
    else:
        del document["manifest"]["counts"]["provider_activations"]
    with pytest.raises(BackupValidationError):
        decode_backup_document(serialize_backup_document(document))


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("provider_key", "not_a_provider", "unknown provider key"),
        ("program", "unknown_program", "does not declare activation program"),
        ("state", "hyperactivated", "undeclared activation state"),
        ("account_key", "", "non-empty account key"),
        ("program", "", "non-empty program key"),
    ],
)
def test_decode_rejects_invalid_provider_activations(field: str, value: Any, message: str) -> None:
    document = encode_backup_document(
        accounts=[],
        settings=None,
        provider_activations=[_make_activation()],
        encryption_key_fingerprint=None,
    )
    document["provider_activations"][0][field] = value
    with pytest.raises(BackupValidationError) as excinfo:
        decode_backup_document(serialize_backup_document(document))
    assert message in str(excinfo.value)


def test_decode_rejects_undeclared_program_for_declared_provider() -> None:
    # Gemini is a declared provider that declares no activation programs: the
    # Antigravity promo must not decode under it.
    document = encode_backup_document(
        accounts=[],
        settings=None,
        provider_activations=[_make_activation("gemini", "pa-gem")],
        encryption_key_fingerprint=None,
    )
    with pytest.raises(BackupValidationError, match="does not declare activation program"):
        decode_backup_document(serialize_backup_document(document))


def test_decode_rejects_duplicate_activation_identity() -> None:
    row = _make_activation()
    document = encode_backup_document(
        accounts=[],
        settings=None,
        provider_activations=[row, row],
        encryption_key_fingerprint=None,
    )
    with pytest.raises(BackupValidationError, match="duplicate activation identity"):
        decode_backup_document(serialize_backup_document(document))


async def test_restore_rejects_activation_overcount_before_writes(db_setup) -> None:
    del db_setup
    await _insert_provider_accounts(_make_provider_account("antigravity", "pa-1"))
    raw = _payload_document(
        [],
        None,
        [_make_provider_account("antigravity", "pa-1")],
        [_make_activation("antigravity", "pa-1")],
    )
    with pytest.raises(BackupValidationError):
        await BackupService(max_provider_activations=0).restore_backup(raw)
    assert await _provider_activations_snapshot() == {}


async def test_restore_refuses_activation_whose_parent_row_is_absent(db_setup) -> None:
    del db_setup
    await _insert_provider_accounts(_make_provider_account("antigravity", "pa-keep", state="paused"))
    before = await _provider_accounts_snapshot()
    raw = _payload_document(
        [],
        None,
        [_make_provider_account("antigravity", "pa-keep", state="active")],
        [_make_activation("antigravity", "pa-missing")],
    )

    with pytest.raises(BackupRestoreError) as excinfo:
        await BackupService().restore_backup(raw)

    assert "no stored provider account" in str(excinfo.value)
    # The refusal is a rollback: the updated parent account row is reverted.
    assert await _provider_accounts_snapshot() == before
    assert await _provider_activations_snapshot() == {}


async def test_restore_failure_rolls_back_provider_activations(db_setup, monkeypatch) -> None:
    del db_setup
    await _insert_provider_accounts(
        _make_provider_account("antigravity", "pa-1"),
        _make_provider_account("antigravity", "pa-2"),
    )
    await _insert_provider_activations(_make_activation("antigravity", "pa-1", state="pending"))
    before = await _provider_activations_snapshot()
    raw = _payload_document(
        [],
        None,
        [
            _make_provider_account("antigravity", "pa-1"),
            _make_provider_account("antigravity", "pa-2"),
        ],
        [
            _make_activation("antigravity", "pa-1", state="revoked"),
            _make_activation("antigravity", "pa-2", state="pending"),
            _make_activation("antigravity", "pa-3", state="pending"),
        ],
    )
    original = BackupService._restore_provider_activation_row

    async def failing_restore(self: BackupService, item: dict[str, Any]):
        if item["account_key"] == "pa-3":
            raise RuntimeError("injected activation apply failure")
        return await original(self, item)

    monkeypatch.setattr(BackupService, "_restore_provider_activation_row", failing_restore)
    with pytest.raises(BackupRestoreError, match="rolled back"):
        await BackupService().restore_backup(raw)
    assert await _provider_activations_snapshot() == before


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


def test_decode_rejects_known_orm_fields_outside_restore_allowlist() -> None:
    document = encode_backup_document(
        accounts=[_make_account()],
        settings=None,
        encryption_key_fingerprint=compute_encryption_key_fingerprint(),
    )
    document["accounts"][0]["delete_requested_at"] = "2026-12-20T00:00:00"
    with pytest.raises(BackupValidationError, match="delete_requested_at"):
        decode_backup_document(serialize_backup_document(document))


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
    stamp = datetime(2026, 1, 1)
    await _seed_settings(sticky_threads_enabled=False, dashboard_session_ttl_seconds=12345, updated_at=stamp)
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
        # Simulate apply in the original timestamp's second and compensation in a later second.
        async with SessionLocal() as session:
            await session.execute(
                update(DashboardSettings).where(DashboardSettings.id == _SETTINGS_ROW_ID).values(updated_at=stamp)
            )
            await session.commit()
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
