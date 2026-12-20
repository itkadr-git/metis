## Purpose

Define the offline, encryption-preserving backup and restore contract for Metis accounts and dashboard settings.

## Requirements

### Requirement: Backup export produces a versioned document

`BackupService.create_backup` MUST produce compact UTF-8 JSON with schema
`metis-account-backup` and schema version `1`, and a manifest recording the
creation time, the account and settings counts, and the encryption-key
fingerprint. The manifest counts MUST agree with the document content, and
decoding MUST refuse documents whose counts disagree.

#### Scenario: Counts agree with content

- **WHEN** a document is created from two accounts and a settings row
- **THEN** the manifest records `accounts: 2` and `settings: 1` and decoding succeeds

#### Scenario: Count mismatch is refused

- **WHEN** a document declares `accounts: 1` but carries two account objects
- **THEN** decoding fails with a validation error and no database write occurs

### Requirement: Backup documents are bounded and strictly validated

The codec MUST refuse any payload exceeding the configured byte bound or the
configured account row bound, and MUST refuse unknown schema names, unknown
schema versions, unknown fields, missing required columns, duplicate payload
account ids, and values that do not match the declared column types or
nullability.

#### Scenario: Out-of-bounds payload is refused

- **WHEN** a restore is invoked with a payload larger than the configured byte
  bound or more account rows than the configured account bound
- **THEN** decoding fails with a validation error before any database write

#### Scenario: Unknown field or bad value type is refused

- **WHEN** a payload carries an account field outside the restorable column
  allowlist or a status value the account status enum does not define
- **THEN** decoding fails with a validation error naming the field or path

### Requirement: Backup preserves ciphertext and excludes plaintext secrets

Export MUST serialize encrypted credential columns (`access_token_encrypted`,
`refresh_token_encrypted`, `id_token_encrypted`) and binary settings columns
as base64 wrappers of the stored ciphertext without decrypting them. The
codec MUST refuse a bare string value in a binary column so plaintext
credential material cannot enter a backup document or a restored row.

#### Scenario: Exported payload contains no plaintext credentials

- **WHEN** an account with encrypted tokens is exported
- **THEN** the raw payload text does not contain the plaintext token material
  and each credential column is a base64 wrapper that decodes to the exact
  stored ciphertext bytes

#### Scenario: Plaintext credential value is refused

- **WHEN** a payload carries a bare string in an encrypted credential column
- **THEN** decoding fails with a validation error naming the field and no
  write occurs

### Requirement: Export excludes pending-deletion rows and restore never resurrects deletion markers

Export MUST skip account rows with a pending-deletion marker
(`delete_requested_at` set). Restore MUST NOT set deletion markers on rows it
creates and MUST clear both `delete_requested_at` and
`delete_history_requested` on rows it touches, matching the existing
credential-replacement semantics.

#### Scenario: Pending-deletion account is not exported

- **WHEN** one account is pending deletion and another is active
- **THEN** the backup document contains only the active account

#### Scenario: Restore onto a marked row clears the markers

- **WHEN** a backup account id matches a row already pending deletion
- **THEN** the restored row has both deletion markers cleared

### Requirement: Restore refuses encryption key mismatch before writing

The manifest fingerprint MUST be checked against the local encryption key
before any write. A credential-bearing backup without a recorded fingerprint,
or with a fingerprint that differs from the local key, MUST be refused: the
restored ciphertext would be undecryptable on the target instance.

#### Scenario: Different key refuses restore

- **WHEN** a backup recorded under another encryption key is restored on this
  instance
- **THEN** the service raises a key-mismatch error and the database is unchanged

#### Scenario: Credential-bearing backup without fingerprint is refused

- **WHEN** a payload carries accounts but no manifest fingerprint
- **THEN** the service refuses the restore before opening a write

### Requirement: Restore validates the entire payload before applying

Restore MUST complete payload validation (schema, version, bounds, counts,
required columns, value types, no duplicate payload account ids) before
applying any change. A validation failure MUST leave the database unchanged.

#### Scenario: Invalid account prevents partial application

- **WHEN** a payload contains one valid account and one account with an
  invalid status value
- **THEN** the service fails with a validation error and no account is
  written

### Requirement: Restore resolves duplicate identities through the existing slot upsert

For a payload account id that does not exist in the target database, restore
MUST insert through `AccountsRepository.upsert_account_slot` so existing
identity slots merge exactly like an account import. For a payload id that
already exists, restore MUST update that row in place. The result MUST
distinguish created rows from updated rows and MUST report payload ids that
resolved to a different existing row id.

#### Scenario: Same identity with different id merges into the slot

- **WHEN** the target database already holds an account with the same ChatGPT
  identity and the payload uses a different account id
- **THEN** the existing row is updated with the payload credentials and
  configuration, no second row is created, and the result reports the
  payload id resolved to the existing row id

#### Scenario: Same id restores in place

- **WHEN** the payload account id equals an existing row id
- **THEN** that row is updated in place and the result reports it as updated

### Requirement: Failed restore rolls back to the pre-apply state

Restore MUST snapshot the restorable columns of existing account rows and the
settings row before applying. If applying or verification fails, the service
MUST run a compensating rollback that deletes rows it inserted, restores
updated rows to their pre-apply column values, and reverts or removes the
settings row it applied, and the database MUST match its pre-restore state.
A rollback that itself fails MUST surface an explicit error instead of
silently leaving partial state.

#### Scenario: Mid-apply failure rolls back accounts and settings

- **WHEN** applying the second of three payload accounts fails
- **THEN** the first inserted account is removed, the updated account is
  restored to its previous column values, untouched settings remain
  unchanged, and the error reports that a rollback ran

#### Scenario: Verification failure rolls back the settings row

- **WHEN** apply succeeds but post-apply verification fails
- **THEN** the inserted account is deleted and the settings row matches its
  pre-restore values

### Requirement: Restore clears dangling settings references and reports them

When the restored settings row references an account (`single_account_id`) or
proxy pool (`upstream_proxy_default_pool_id`) that does not exist after
restore, the service MUST set that field to null and report the cleared field
names in the result. References resolvable after restore MUST be preserved.

#### Scenario: Dangling pool reference is cleared

- **WHEN** the backup settings reference a proxy pool row absent from the
  target database
- **THEN** the restored settings row stores null for the pool reference and
  the result reports the cleared field

#### Scenario: Reference resolvable after restore is preserved

- **WHEN** the referenced account id is part of the restored payload
- **THEN** the setting keeps the reference and nothing is reported as cleared

### Requirement: The backup service stays offline

The service MUST expose no HTTP route and make no network calls: it reads and
writes only the configured database through existing repositories. Operator
surfaces built on it later MUST add account-selection and settings cache
invalidation, audit logging, and their own authorization before invoking it.

#### Scenario: No API surface is registered

- **WHEN** the application routes are built
- **THEN** no route is registered for backup or restore operations
