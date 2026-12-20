# Design: Add offline account/settings backup-restore service

## Context

Metis keeps accounts and dashboard settings in one store (SQLite or
PostgreSQL) with Fernet-encrypted credentials whose key lives beside the
instance (`encryption.key`). Existing recovery paths cover whole-file SQLite
backup before migrations and corruption rebuilds, but there is no owned way
to export and re-import the provider-neutral account state and operator
settings after a failed migration, bad bulk edit, or rebuild onto new
hardware. Raw SQL copies bypass identity-slot deduplication, risk plaintext
token handling, and have no validation or rollback story.

## Decisions

### D1. Payload format is versioned bounded JSON, not a database dump

`metis-account-backup` version 1 is a fixed-shape JSON document. Fixed shape
lets the codec validate against the ORM column metadata (allowlist, types,
nullability), keeps the document readable offline, and makes bounds explicit:
64 MiB per payload and 1000 accounts by default, checked before JSON parsing
and before per-row work. A fixed schema version also gives a clean refusal
path when the model evolves (version 2 changes the codec, not the reader's
guesswork). Byte bound first, then structure, then per-column checks.

### D2. Ciphertext travels verbatim; plaintext is unrepresentable

Encrypted columns serialize as `{"enc": "base64", "data": ...}` wrappers of
the exact stored bytes. The service never holds plaintext tokens: export
reads bytes, restore writes bytes. A bare string in a binary column is a
validation error, so a hand-written or mutated payload cannot smuggle
plaintext credentials into the store. The manifest records
`sha256:<hex>` over the encryption key using the existing
`compute_encryption_key_fingerprint` helper, reusing the fingerprint the
replica-startup sentinel already stamps.

### D3. Key fingerprint gates restore, not export

Restoring ciphertext under a different key yields rows that decrypt to
nothing at first use — worse than refusing. Restore refuses credential-bearing
payloads whose fingerprint is missing or differs from the local key, before
any write. Settings-only payloads may restore without a fingerprint (they
contain no key-dependent material). Same-instance restores always match;
instance migrations must carry the `encryption.key` with the backup.

### D4. Export scope: provider-neutral state only

Accounts export identity, encrypted credentials, operator configuration
(alias, routing policy, warmup, security-work flags), lifecycle status and
reason. Excluded as non-portable runtime state: `created_at`,
`reset_at`, `blocked_at`, `delete_requested_at`, `delete_history_requested`.
Rows pending deletion are hidden from the operator's view and unroutable;
exporting them would resurrect accounts the operator deleted, so they are
skipped. Restore mirrors the existing credential-replacement semantics by
clearing deletion markers on rows it touches.

Settings restore covers every `dashboard_settings` column except the
singleton `id`, derived from the mapper so future columns are covered
without editing the backup module. This includes auth/session state
(guest hash, bootstrap token, telemetry key): an operational restore targets
the same instance or one migrated with the same key file, and partial
auth-state restores would strand operators (e.g. a bootstrap token whose
hash did not travel). The fingerprint gate covers the cross-key case.

### D5. Duplicate identity handling reuses the account slot upsert

Inserts go through `AccountsRepository.upsert_account_slot`, the same
duplication-aware path `AccountsService.import_account` uses, so a backup
restore cannot create parallel identities for the same ChatGPT seat.
A payload id that already exists restores in place (the deterministic
same-account path), and operator-configuration columns the slot upsert
deliberately does not touch (`alias`, `routing_policy`,
`subscription_expires_on`, `seller_url`, `limit_warmup_enabled`,
`security_work_authorized`) are applied afterwards by the backup service.
`AccountsService.import_account` itself is not reused because it parses
auth.json, resolves upstream routes, and triggers usage refreshes — network
work this offline service must not do.

### D6. Transactionality is validation-first plus compensating rollback

The repositories the service reuses commit internally
(`upsert_account_slot`, settings `get_or_create`), so one SQL transaction
cannot wrap a whole restore without modifying existing files. Instead:

1. Validate the entire payload (pure, no session).
2. Verify the key fingerprint (no write).
3. Snapshot restorable columns of all account rows and the settings row.
4. Apply accounts, then settings, then verify post-conditions.
5. On any failure (including cancellation), run a compensating rollback:
   delete rows this restore inserted, restore pre-image column values on
   rows it updated, revert the settings row to its pre-image (or drop the
   row this restore created), and escalate if the rollback itself fails.

The snapshots are bounded by the same account bound, so step 3 is cheap and
the rollback is total for touched state. Concurrent writers between snapshot
and compensation can still interleave — restores are an operator-run,
offline-time operation (Non-Goal: online concurrent-restore serialization),
and the rollback failure path surfaces loudly instead of pretending success.

### D7. Safe errors, silent on contents

`BackupValidationError` (payload malformed, out of bounds, key mismatch) is
raised entirely before writes; `BackupRestoreError` covers apply/verification
and rollback failures and always states whether a rollback ran. Messages
carry field paths, counts, and truncated key fingerprints — never payload
contents or token material. Unexpected runtime failures are wrapped in
`BackupRestoreError` with the cause chained; `CancelledError` and the
service's own errors keep their identity after compensation.

### D8. Dangling references degrade explicitly

`upstream_proxy_default_pool_id` has a real foreign key; restoring it
against a target without that pool row would fail the whole restore for
cosmetic state. Both it and `single_account_id` (no FK, dangling = off by
convention) are checked against post-restore rows: missing references become
null and are reported in `cleared_settings_references`. References satisfied
by payload accounts are preserved.

### D9. One operator surface: bounded preset-admin dashboard routes

The service ships with exactly one caller surface: `GET /api/backup/export`
and `POST /api/backup/restore` under `/api/backup`, included in `app/main.py`
behind the shared `require_preset_admin` gate (the router-level pattern the
autologin and provider-account surfaces use) plus per-route dashboard admin
and write dependencies. The service itself still makes no network calls,
starts no background work, and touches no cache singletons on its own.

Export is served as an `application/json` attachment with a generated
`metis-account-backup-<UTC timestamp>.json` filename under the same
no-store cache posture as the account auth export: the payload carries
credential ciphertext and sensitive settings columns, so plain read access
is deliberately insufficient. Restore reads its body under the codec byte
bound at the route (the ingress body-limit middleware already caps dashboard
bodies below it), and maps `BackupValidationError`, `BackupKeyMismatchError`
and `BackupRestoreError` onto fixed dashboard envelopes
(`backup_payload_invalid`, `backup_key_mismatch`, `backup_restore_failed`)
that carry no exception text; the backup exception stays chained on the
raised dashboard error for server-side diagnostics only.

After a successful restore the route invalidates the settings cache, the
account-selection cache and the upstream route cache -- restored account
rows change selection inputs, and the restored settings row carries
route-resolver inputs (`upstream_proxy_routing_enabled`,
`upstream_proxy_default_pool_id`), the same inputs the settings surface
invalidates the route cache for -- through the shared invalidation
mechanisms (each drop fires its cross-replica bus bump). Both operations
write audit events whose details carry identity and counts only; no route
logs payload contents or credential material. Route-level coverage lives in
`tests/integration/test_backup_api.py` against the isolated test database.

### D10. Provider accounts ride version 1 as an optional paired section

New exports always carry `provider_accounts` and its manifest count. Historical
version-1 documents may omit both; presenting exactly one is invalid. Restore
uses direct ORM identity upserts because `ProviderAccountRepository.upsert`
accepts plaintext and re-encrypts it, while backup restore must preserve the
stored ciphertext exactly. Decode enforces the provider registry and lifecycle
vocabulary so restored rows remain readable by the fail-closed domain store.
Provider rows outside the payload are never deleted.

## Risks / Trade-offs

- Restored accounts enter the pool with stale `last_refresh`; the auth
  guardian/usage refresh treats them as due for refresh, which is the desired
  post-restore behavior.
- Restoring settings auth state (guest hash, bootstrap token) under the same
  key is intentional DR semantics; operators rotating credentials should
  re-rotate after a deliberate restore.
- The compensating rollback is not a database transaction: a process crash
  mid-restore leaves applied rows (the next restore attempt re-applies
  idempotently — same ids update in place).
