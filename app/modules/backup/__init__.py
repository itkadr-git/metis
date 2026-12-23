"""Encryption-preserving account/provider/settings backup and restore.

The service touches only the configured database and makes no network calls.
The separately authorized dashboard API in ``api.py`` invokes it for preset
administrators (see the ``account-backup-restore`` OpenSpec capability).
"""

from __future__ import annotations

from app.modules.backup.codec import (
    BACKUP_SCHEMA_NAME,
    BACKUP_SCHEMA_VERSION,
    BackupDocument,
    BackupManifest,
    decode_backup_document,
    encode_backup_document,
    serialize_backup_document,
)
from app.modules.backup.errors import (
    BackupError,
    BackupKeyMismatchError,
    BackupRestoreError,
    BackupRollbackError,
    BackupValidationError,
)
from app.modules.backup.service import BackupRestoreResult, BackupService

__all__ = [
    "BACKUP_SCHEMA_NAME",
    "BACKUP_SCHEMA_VERSION",
    "BackupDocument",
    "BackupError",
    "BackupKeyMismatchError",
    "BackupManifest",
    "BackupRestoreError",
    "BackupRestoreResult",
    "BackupRollbackError",
    "BackupService",
    "BackupValidationError",
    "decode_backup_document",
    "encode_backup_document",
    "serialize_backup_document",
]
