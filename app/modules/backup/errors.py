"""Error taxonomy for the offline backup/restore service.

Messages MUST stay safe to log or show an operator: they carry field names,
counts and key fingerprints but never credential material or raw payload
contents.
"""

from __future__ import annotations


class BackupError(Exception):
    """Base class for backup/restore failures."""


class BackupValidationError(BackupError):
    """The payload is malformed, out of bounds, or semantically invalid.

    Raised entirely before any database write: a validation failure can never
    leave a partial restore behind.
    """


class BackupKeyMismatchError(BackupValidationError):
    """The backup was produced under a different encryption key.

    Restoring credential ciphertext under another key would persist blobs the
    target instance can never decrypt, so the restore refuses before writing.
    """


class BackupRestoreError(BackupError):
    """A restore failed after (or while) applying changes.

    A failed compensating rollback raises the more specific BackupRollbackError.
    """


class BackupRollbackError(BackupRestoreError):
    """Compensation failed and committed restore changes may still be present."""
