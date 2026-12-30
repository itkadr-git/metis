"""Offline backup/restore for account, provider-account and settings data.

Scope (see the ``account-backup-restore`` OpenSpec capability):

- ``create_backup`` exports restorable account rows (excluding rows with a
  pending-deletion marker), provider-account rows, provider-activation rows
  and the dashboard settings row into a versioned, bounded JSON document.
  Credential ciphertext is preserved verbatim; nothing is decrypted and no
  plaintext enters the payload. Activation rows are pure declared-state
  records and carry no credential column at all.
- ``restore_backup`` validates the whole payload first, verifies the
  encryption-key fingerprint, then applies accounts through the existing
  ``AccountsRepository`` slot upsert, provider accounts through direct identity
  upserts, activation rows through direct identity upserts after their parent
  account rows, and settings through ``SettingsRepository``. Any failure
  triggers a compensating rollback built from pre-apply column snapshots.
  Failed compensation raises ``BackupRollbackError``. Restores upsert only the
  listed identities: rows absent from the payload -- accounts, provider
  accounts or activations -- are left untouched.

The service performs no network calls, starts no background work, and registers
no routes itself. The authorized dashboard surface in ``api.py`` adds audit
logging and settings, account-selection and upstream-route cache invalidation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.attributes import flag_modified

from app.core.config.key_fingerprint import compute_encryption_key_fingerprint
from app.db.models import (
    Account,
    DashboardSettings,
    DashboardUser,
    ProviderAccount,
    ProviderAccountModelSync,
    ProviderActivation,
    ProxyPool,
)
from app.db.session import SessionLocal
from app.modules.account_providers.catalog_repository import invalidate_project_inventory
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.accounts.repository import AccountsRepository
from app.modules.backup.codec import (
    _ACCOUNT_BACKUP_COLUMNS,
    _PROVIDER_ACCOUNT_BACKUP_COLUMNS,
    _PROVIDER_ACCOUNT_IDENTITY_COLUMNS,
    _PROVIDER_ACTIVATION_BACKUP_COLUMNS,
    _PROVIDER_ACTIVATION_IDENTITY_COLUMNS,
    DEFAULT_MAX_ACCOUNTS,
    DEFAULT_MAX_BACKUP_BYTES,
    DEFAULT_MAX_PROVIDER_ACCOUNTS,
    DEFAULT_MAX_PROVIDER_ACTIVATIONS,
    BackupDocument,
    _settings_backup_columns,
    decode_backup_document,
    encode_backup_document,
    serialize_backup_document,
)
from app.modules.backup.errors import BackupError, BackupKeyMismatchError, BackupRestoreError, BackupRollbackError
from app.modules.settings.repository import SettingsRepository

_SETTINGS_ROW_ID = 1
_FINGERPRINT_DISPLAY_CHARS = 12


@dataclass(slots=True)
class BackupRestoreResult:
    """Outcome of a successful restore.

    ``accounts_created`` holds resolved row ids inserted by this restore,
    ``accounts_updated`` the resolved row ids of pre-existing rows that were
    updated (same-id restore or merged slot identity), and
    ``account_id_resolutions`` maps payload ids to a different resolved row id
    when the slot upsert merged the payload account into an existing identity
    slot. ``provider_accounts_created`` and ``provider_accounts_updated`` hold
    composite (provider key, account key) identities, and
    ``provider_activations_created``/``provider_activations_updated`` hold
    (provider key, account key, program) triples.
    ``cleared_settings_references`` names settings fields set to null because
    the referenced row does not exist.
    """

    accounts_created: list[str] = field(default_factory=list)
    accounts_updated: list[str] = field(default_factory=list)
    account_id_resolutions: dict[str, str] = field(default_factory=dict)
    provider_accounts_created: list[tuple[str, str]] = field(default_factory=list)
    provider_accounts_updated: list[tuple[str, str]] = field(default_factory=list)
    provider_activations_created: list[tuple[str, str, str]] = field(default_factory=list)
    provider_activations_updated: list[tuple[str, str, str]] = field(default_factory=list)
    settings_restored: bool = False
    cleared_settings_references: list[str] = field(default_factory=list)


class BackupService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        *,
        max_accounts: int = DEFAULT_MAX_ACCOUNTS,
        max_provider_accounts: int = DEFAULT_MAX_PROVIDER_ACCOUNTS,
        max_provider_activations: int = DEFAULT_MAX_PROVIDER_ACTIVATIONS,
        max_payload_bytes: int = DEFAULT_MAX_BACKUP_BYTES,
    ) -> None:
        self._session_factory = session_factory or SessionLocal
        self._max_accounts = max_accounts
        self._max_provider_accounts = max_provider_accounts
        self._max_provider_activations = max_provider_activations
        self._max_payload_bytes = max_payload_bytes

    async def create_backup(self) -> bytes:
        """Export the restorable state as versioned bounded JSON bytes."""
        fingerprint = compute_encryption_key_fingerprint()
        async with self._session_factory() as session:
            accounts = (
                await session.scalars(
                    select(Account).where(Account.delete_requested_at.is_(None)).order_by(Account.id.asc())
                )
            ).all()
            provider_accounts = (
                await session.scalars(
                    select(ProviderAccount).order_by(
                        ProviderAccount.provider_key.asc(),
                        ProviderAccount.account_key.asc(),
                    )
                )
            ).all()
            provider_activations = (
                await session.scalars(
                    select(ProviderActivation).order_by(
                        ProviderActivation.provider_key.asc(),
                        ProviderActivation.account_key.asc(),
                        ProviderActivation.program.asc(),
                    )
                )
            ).all()
            settings = await session.get(DashboardSettings, _SETTINGS_ROW_ID)
        document = encode_backup_document(
            accounts=accounts,
            settings=settings,
            provider_accounts=provider_accounts,
            provider_activations=provider_activations,
            encryption_key_fingerprint=fingerprint,
        )
        return serialize_backup_document(document)

    async def restore_backup(self, raw: bytes | str) -> BackupRestoreResult:
        """Validate and apply a backup payload, rolling back on any failure."""
        document = decode_backup_document(
            raw,
            max_bytes=self._max_payload_bytes,
            max_accounts=self._max_accounts,
            max_provider_accounts=self._max_provider_accounts,
            max_provider_activations=self._max_provider_activations,
        )
        self._verify_encryption_fingerprint(document)

        account_pre_images = await self._snapshot_accounts()
        provider_pre_images = await self._snapshot_provider_accounts()
        activation_pre_images = await self._snapshot_provider_activations()
        settings_pre_image, settings_existed = await self._snapshot_settings()

        created_ids: list[str] = []
        updated_ids: list[str] = []
        resolutions: dict[str, str] = {}
        provider_created: list[tuple[str, str]] = []
        provider_updated: list[tuple[str, str]] = []
        activation_created: list[tuple[str, str, str]] = []
        activation_updated: list[tuple[str, str, str]] = []
        settings_restored = False
        cleared_references: list[str] = []
        try:
            for item in document.accounts:
                resolved_id, was_created = await self._restore_account_row(item)
                if was_created:
                    created_ids.append(resolved_id)
                else:
                    updated_ids.append(resolved_id)
                payload_id = cast("str", item["id"])
                if resolved_id != payload_id:
                    resolutions[payload_id] = resolved_id
            for item in document.provider_accounts:
                identity, was_created = await self._restore_provider_account_row(item)
                if was_created:
                    provider_created.append(identity)
                else:
                    provider_updated.append(identity)
            for item in document.provider_activations:
                identity, was_created = await self._restore_provider_activation_row(item)
                if was_created:
                    activation_created.append(identity)
                else:
                    activation_updated.append(identity)
            if document.settings is not None:
                cleared_references = await self._restore_settings_row(document.settings)
                settings_restored = True
            await self._verify_restore(document, resolutions, settings_restored)
        except BaseException as exc:
            await self._compensate(
                created_ids=created_ids,
                account_pre_images=account_pre_images,
                provider_pre_images=provider_pre_images,
                provider_created=provider_created,
                provider_updated=provider_updated,
                activation_pre_images=activation_pre_images,
                activation_created=activation_created,
                settings_pre_image=settings_pre_image,
                settings_existed=settings_existed,
                settings_was_restored=settings_restored,
            )
            # Own failures and cancellation keep their identity; any other
            # runtime failure surfaces as a restore error that says the
            # compensating rollback ran.
            if isinstance(exc, Exception) and not isinstance(exc, BackupError):
                raise BackupRestoreError("restore failed; applied changes were rolled back") from exc
            raise

        return BackupRestoreResult(
            accounts_created=created_ids,
            accounts_updated=updated_ids,
            account_id_resolutions=resolutions,
            provider_accounts_created=provider_created,
            provider_accounts_updated=provider_updated,
            provider_activations_created=activation_created,
            provider_activations_updated=activation_updated,
            settings_restored=settings_restored,
            cleared_settings_references=cleared_references,
        )

    def _verify_encryption_fingerprint(self, document: BackupDocument) -> None:
        backup_fingerprint = document.manifest.encryption_key_fingerprint
        if (document.accounts or document.provider_accounts) and backup_fingerprint is None:
            raise BackupKeyMismatchError(
                "backup manifest does not record an encryption key fingerprint; "
                "refusing to restore credential ciphertext without key provenance",
            )
        if backup_fingerprint is None:
            return
        current_fingerprint = compute_encryption_key_fingerprint()
        if backup_fingerprint != current_fingerprint:
            raise BackupKeyMismatchError(
                "backup was produced with a different encryption key "
                f"({backup_fingerprint[: len('sha256:') + _FINGERPRINT_DISPLAY_CHARS]}...); restoring would "
                "persist credentials this instance cannot decrypt. Mount the backup's encryption.key "
                "(or rotate the backup) and retry.",
            )

    async def _snapshot_accounts(self) -> dict[str, dict[str, Any]]:
        """Pre-apply column snapshots of every account row (bounded by the row bound)."""
        async with self._session_factory() as session:
            rows = (await session.scalars(select(Account))).all()
        return {row.id: _snapshot_account(row) for row in rows}

    async def _snapshot_provider_accounts(self) -> dict[tuple[str, str], dict[str, Any]]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(ProviderAccount, ProviderAccountModelSync).outerjoin(ProviderAccountModelSync)
                )
            ).all()
        snapshots = {}
        for row, sync in rows:
            snapshot = _snapshot_provider_account(row)
            if sync is not None:
                snapshot["_sync"] = (sync.attempt_id, sync.status, sync.grant_refreshed_at, sync.last_success_at)
            snapshots[(row.provider_key, row.account_key)] = snapshot
        return snapshots

    async def _snapshot_provider_activations(self) -> dict[tuple[str, str, str], dict[str, Any]]:
        async with self._session_factory() as session:
            rows = (await session.scalars(select(ProviderActivation))).all()
        return {(row.provider_key, row.account_key, row.program): _snapshot_provider_activation(row) for row in rows}

    async def _snapshot_settings(self) -> tuple[dict[str, Any] | None, bool]:
        async with self._session_factory() as session:
            row = await session.get(DashboardSettings, _SETTINGS_ROW_ID)
        if row is None:
            return None, False
        return _snapshot_settings(row), True

    async def _restore_account_row(self, item: dict[str, Any]) -> tuple[str, bool]:
        """Restore one account, returning its resolved row id and whether it was inserted.

        A payload id that already exists is restored in place (faithful update).
        Otherwise the insert goes through the existing slot upsert so duplicate
        identities merge exactly like an account import would.
        """
        payload_id = cast("str", item["id"])
        async with self._session_factory() as session:
            existing = await session.get(Account, payload_id)
            if existing is not None:
                _apply_account_values(existing, item)
                await session.commit()
                return existing.id, False
            transient = _build_transient_account(item)
            saved = await AccountsRepository(session).upsert_account_slot(transient)
            _apply_account_values(saved, item)
            await session.commit()
            return saved.id, saved.id == payload_id

    async def _restore_provider_account_row(self, item: dict[str, Any]) -> tuple[tuple[str, str], bool]:
        """Restore one composite identity without decrypting or re-encrypting credentials."""
        identity = (cast("str", item["provider_key"]), cast("str", item["account_key"]))
        values = dict(item)
        owner_user_id = values.get("owner_user_id")
        async with self._session_factory() as session:
            if owner_user_id is not None and await session.get(DashboardUser, owner_user_id) is None:
                values["owner_user_id"] = None
            existing = await session.get(ProviderAccount, identity, with_for_update=True)
            if existing is None:
                session.add(_build_transient_provider_account(values))
            else:
                inventory_changed = _provider_inventory_changed(existing, values)
                _apply_provider_account_values(existing, values)
                if inventory_changed:
                    await session.flush()
                    await invalidate_project_inventory(session, *identity)
            await session.commit()
        return identity, existing is None

    async def _restore_provider_activation_row(self, item: dict[str, Any]) -> tuple[tuple[str, str, str], bool]:
        """Restore one activation triple after its parent account row exists."""
        identity = (
            cast("str", item["provider_key"]),
            cast("str", item["account_key"]),
            cast("str", item["program"]),
        )
        async with self._session_factory() as session:
            if await session.get(ProviderAccount, identity[:2]) is None:
                raise BackupRestoreError(
                    "restore failed: activation "
                    f"{identity[0]}/{identity[1]}/{identity[2]} has no stored provider account"
                )
            existing = await session.get(ProviderActivation, identity)
            if existing is None:
                session.add(_build_transient_provider_activation(item))
            else:
                _apply_provider_activation_values(existing, item)
            await session.commit()
        return identity, existing is None

    async def _restore_settings_row(self, item: dict[str, Any]) -> list[str]:
        cleared: list[str] = []
        values = dict(item)
        async with self._session_factory() as session:
            pool_id = values.get("upstream_proxy_default_pool_id")
            if pool_id is not None and await session.get(ProxyPool, pool_id) is None:
                values["upstream_proxy_default_pool_id"] = None
                cleared.append("upstream_proxy_default_pool_id")
            single_account_id = values.get("single_account_id")
            if single_account_id is not None and await session.get(Account, single_account_id) is None:
                values["single_account_id"] = None
                cleared.append("single_account_id")
            row = await SettingsRepository(session).get_or_create()
            for key, value in values.items():
                setattr(row, key, value)
            await session.commit()
        return cleared

    async def _verify_restore(
        self,
        document: BackupDocument,
        resolutions: dict[str, str],
        settings_restored: bool,
    ) -> None:
        async with self._session_factory() as session:
            for item in document.accounts:
                payload_id = cast("str", item["id"])
                resolved_id = resolutions.get(payload_id, payload_id)
                if await session.get(Account, resolved_id) is None:
                    raise BackupRestoreError(
                        f"restore verification failed: account {resolved_id} is missing after apply",
                    )
            for item in document.provider_accounts:
                identity = (cast("str", item["provider_key"]), cast("str", item["account_key"]))
                if await session.get(ProviderAccount, identity) is None:
                    raise BackupRestoreError(
                        "restore verification failed: provider account "
                        f"{identity[0]}/{identity[1]} is missing after apply",
                    )
            for item in document.provider_activations:
                identity = (
                    cast("str", item["provider_key"]),
                    cast("str", item["account_key"]),
                    cast("str", item["program"]),
                )
                if await session.get(ProviderActivation, identity) is None:
                    raise BackupRestoreError(
                        "restore verification failed: provider activation "
                        f"{identity[0]}/{identity[1]}/{identity[2]} is missing after apply",
                    )
            if settings_restored and await session.get(DashboardSettings, _SETTINGS_ROW_ID) is None:
                raise BackupRestoreError("restore verification failed: settings row is missing after apply")

    async def _compensate(
        self,
        *,
        created_ids: list[str],
        account_pre_images: dict[str, dict[str, Any]],
        provider_pre_images: dict[tuple[str, str], dict[str, Any]],
        provider_created: list[tuple[str, str]],
        provider_updated: list[tuple[str, str]],
        activation_pre_images: dict[tuple[str, str, str], dict[str, Any]],
        activation_created: list[tuple[str, str, str]],
        settings_pre_image: dict[str, Any] | None,
        settings_existed: bool,
        settings_was_restored: bool,
    ) -> None:
        """Undo applied changes so a failed restore leaves no partial state.

        Rows this restore inserted are deleted; rows it updated are restored
        from their pre-apply column snapshots; the settings row reverts to its
        pre-image, or is removed when this restore created it. A compensation
        failure escalates instead of being swallowed.
        """
        created_set = set(created_ids)
        provider_created_set = set(provider_created)
        activation_created_set = set(activation_created)
        try:
            async with self._session_factory() as session:
                rows = (await session.scalars(select(Account))).all()
                for row in rows:
                    if row.id in created_set:
                        await session.delete(row)
                    elif row.id in account_pre_images:
                        _apply_account_snapshot(row, account_pre_images[row.id])
                for identity in sorted(provider_created + provider_updated):
                    row = await session.get(ProviderAccount, identity, with_for_update=True)
                    if row is None:
                        continue
                    if identity in provider_created_set:
                        await session.delete(row)
                    elif identity in provider_pre_images:
                        snapshot = provider_pre_images[identity].copy()
                        proof = snapshot.pop("_sync", None)
                        inventory_changed = _provider_inventory_changed(row, snapshot)
                        _apply_provider_account_snapshot(row, snapshot)
                        if inventory_changed:
                            await session.flush()
                            sync = await session.get(ProviderAccountModelSync, identity, with_for_update=True)
                            if sync is not None:
                                if proof and sync.attempt_id == proof[0]:
                                    _, sync.status, sync.grant_refreshed_at, sync.last_success_at = proof
                                else:
                                    await invalidate_project_inventory(session, *identity)
                activation_rows = (await session.scalars(select(ProviderActivation))).all()
                for row in activation_rows:
                    identity = (row.provider_key, row.account_key, row.program)
                    if identity in activation_created_set:
                        await session.delete(row)
                    elif identity in activation_pre_images:
                        _apply_provider_activation_snapshot(row, activation_pre_images[identity])
                if settings_was_restored:
                    settings_row = await session.get(DashboardSettings, _SETTINGS_ROW_ID)
                    if settings_pre_image is not None and settings_row is not None:
                        _apply_settings_snapshot(settings_row, settings_pre_image)
                        if session.is_modified(settings_row):
                            # An equal timestamp would otherwise be omitted and replaced by onupdate=now().
                            flag_modified(settings_row, "updated_at")
                    elif settings_pre_image is None and not settings_existed and settings_row is not None:
                        await session.delete(settings_row)
                await session.commit()
        except Exception as exc:
            raise BackupRollbackError(
                "restore failed and the compensating rollback also failed; "
                "the database may hold partial restore state and needs manual inspection",
            ) from exc


def _snapshot_account(row: Account) -> dict[str, Any]:
    snapshot = {key: getattr(row, key) for key in _ACCOUNT_BACKUP_COLUMNS}
    # Local rollback must reinstate pending work that credential replacement clears.
    if row.delete_requested_at is not None:
        snapshot["delete_requested_at"] = row.delete_requested_at
        snapshot["delete_history_requested"] = row.delete_history_requested
    return snapshot


def _snapshot_provider_account(row: ProviderAccount) -> dict[str, Any]:
    return {key: getattr(row, key) for key in _PROVIDER_ACCOUNT_BACKUP_COLUMNS}


def _snapshot_provider_activation(row: ProviderActivation) -> dict[str, Any]:
    return {key: getattr(row, key) for key in _PROVIDER_ACTIVATION_BACKUP_COLUMNS}


def _snapshot_settings(row: DashboardSettings) -> dict[str, Any]:
    return {key: getattr(row, key) for key in _settings_backup_columns()}


def _build_transient_account(item: dict[str, Any]) -> Account:
    values = {key: value for key, value in item.items() if key != "id"}
    return Account(id=cast("str", item["id"]), **values)


def _apply_account_values(row: Account, item: dict[str, Any]) -> None:
    """Write every restorable column onto a persistent row.

    Restoring never resurrects a pending deletion: the markers are cleared,
    mirroring the credential-replacement semantics of the existing slot upsert.
    """
    for key, value in item.items():
        if key == "id":
            continue
        setattr(row, key, value)
    row.delete_requested_at = None
    row.delete_history_requested = False


def _apply_account_snapshot(row: Account, snapshot: dict[str, Any]) -> None:
    for key, value in snapshot.items():
        setattr(row, key, value)


def _apply_settings_snapshot(row: DashboardSettings, snapshot: dict[str, Any]) -> None:
    for key, value in snapshot.items():
        setattr(row, key, value)


def _build_transient_provider_account(item: dict[str, Any]) -> ProviderAccount:
    return ProviderAccount(**item)


def _build_transient_provider_activation(item: dict[str, Any]) -> ProviderActivation:
    return ProviderActivation(**item)


def _provider_inventory_changed(row: ProviderAccount, values: dict[str, Any]) -> bool:
    return row.provider_project_id != values.get("provider_project_id") or (
        row.provider_key == ProviderKey.GEMINI.value
        and (
            row.identity_subject != values.get("identity_subject")
            or row.access_token_encrypted != values["access_token_encrypted"]
            or row.last_refresh != values["last_refresh"]
        )
    )


def _apply_provider_account_values(row: ProviderAccount, item: dict[str, Any]) -> None:
    if "access_expires_at" not in item:
        row.access_expires_at = None
    if "provider_project_id" not in item:
        row.provider_project_id = None
    if row.provider_key == ProviderKey.GEMINI.value and "identity_subject" not in item:
        row.identity_subject = None
    if "owner_user_id" not in item:
        row.owner_user_id = None
    for key, value in item.items():
        if key not in _PROVIDER_ACCOUNT_IDENTITY_COLUMNS:
            setattr(row, key, value)


def _apply_provider_account_snapshot(row: ProviderAccount, snapshot: dict[str, Any]) -> None:
    for key, value in snapshot.items():
        setattr(row, key, value)


def _apply_provider_activation_values(row: ProviderActivation, item: dict[str, Any]) -> None:
    for key, value in item.items():
        if key not in _PROVIDER_ACTIVATION_IDENTITY_COLUMNS:
            setattr(row, key, value)


def _apply_provider_activation_snapshot(row: ProviderActivation, snapshot: dict[str, Any]) -> None:
    for key, value in snapshot.items():
        setattr(row, key, value)
