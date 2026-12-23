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
- Include provider activation rows the same way: identity-and-declared-state
  records under the provider-account identity, with their paired count,
  bounds, validation (registered provider, program declared by that
  provider), parent-existence refusal with rollback, and no credential
  column to encrypt.
- Enforce restorable-column allowlists and roll back provider-account and
  activation changes together with accounts and settings.
- Expose the service through a bounded, preset-admin dashboard surface:
  `GET /api/backup/export` downloads the document as a no-store attachment
  with a safe generated filename, and `POST /api/backup/restore` applies a
  bounded JSON body. Both sit behind dashboard admin and write access plus
  preset-admin gating; restore invalidates the settings, account-selection
  and upstream-route caches through the shared mechanisms and writes
  counts-only audit events (export audits the same way), with fixed error
  envelopes that carry no exception internals or payload contents.

## Non-Goals

- No CLI command, scheduler, frontend page, or automatic backup: the
  dashboard routes added here stay the service's only operator surface, and
  any further surface (CLI, scheduler) must add the same authorization,
  cache invalidation and audit duties at that surface.
- No backup file storage, rotation, or transfer management; the caller owns
  the returned bytes.
- No usage history, request logs, rollups, API keys, proxy pools, bridge
  sessions, or dashboard users: accounts, provider accounts, activation
  records and settings only.
- No cross-schema-version migration of backups; a document from a newer
  schema version is refused.

## Impact

- Affected specs: new `account-backup-restore` capability.
- Affected code: `app/modules/backup/**` (codec, service, dashboard
  `api.py`), router wiring in `app/main.py`, `tests/unit/test_backup.py` and
  `tests/integration/test_backup_api.py`; no schema migration or runtime
  settings.
