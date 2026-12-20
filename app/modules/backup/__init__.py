"""Offline account/settings backup and restore (no API surface).

Provider-neutral operational backup of account identity, encrypted
credentials, operator configuration and the dashboard settings row. The
service only touches the database through existing repositories: it makes no
network calls and exposes no routes (see the ``account-backup-restore``
OpenSpec capability).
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
    "BackupService",
    "BackupValidationError",
    "decode_backup_document",
    "encode_backup_document",
    "serialize_backup_document",
]
