# Change: Add offline account/settings backup-restore service

## Why

Operators run Metis on a single database store and have no owned way to
capture provider-neutral account state (identity, encrypted credentials,
operator configuration) plus the dashboard settings row, or to restore it
after a failed migration, bad bulk edit, or instance rebuild. Ad-hoc SQL
copies bypass identity-slot deduplication, can leak plaintext credentials,
and have no validation or rollback story.

## What Changes

- Add `app/modules/backup/` with `BackupService.create_backup` and
  `BackupService.restore_backup` operating on the configured database.
- Export a versioned, bounded JSON document (schema
  `metis-account-backup`, version 1) whose manifest records creation time,
  row counts, and the encryption-key fingerprint.
- Preserve credential ciphertext verbatim (base64 wrappers); never decrypt,
  never accept plaintext secrets in a payload.
- Restore validates the whole payload before any write, refuses encryption
  key mismatches, inserts accounts through the existing
  `AccountsRepository` slot upsert (duplicate-identity handling), restores
  the settings row through `SettingsRepository`, and compensates every
  applied change when apply or verification fails.
- Exclude pending-deletion rows from export and never resurrect deletion
  markers on restore.
- Include durable provider accounts as an optional, paired version-1 section,
  preserving backward compatibility, ciphertext and composite identity.
- Enforce restorable-column allowlists and roll back provider-account changes
  together with accounts and settings.

## Non-Goals

- No API route, dashboard surface, CLI command, scheduler, or automatic
  backup: the service is callable offline (tests today); wiring an operator
  surface is a follow-up and must add cache invalidation, audit events, and
  operator authorization at that surface.
- No backup file storage, rotation, or transfer management; the caller owns
  the returned bytes.
- No usage history, request logs, rollups, API keys, proxy pools, bridge
  sessions, or dashboard users: accounts, provider accounts and settings only.
- No cross-schema-version migration of backups; a document from a newer
  schema version is refused.

## Impact

- Affected specs: new `account-backup-restore` capability.
- Affected code: `app/modules/backup/**` and `tests/unit/test_backup.py`;
  no schema migration or runtime settings.
