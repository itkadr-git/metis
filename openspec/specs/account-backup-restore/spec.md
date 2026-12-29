## Purpose

Define the offline, encryption-preserving backup and restore contract for Metis accounts, provider accounts and dashboard settings.

## Requirements

### Requirement: Backup export produces a versioned document

`BackupService.create_backup` MUST produce compact UTF-8 JSON with schema
`metis-account-backup` and version `1`. The manifest MUST record creation time,
encryption-key fingerprint and counts matching accounts, provider accounts,
provider activations and settings. New exports MUST include `provider_accounts`
and `provider_activations` together with their counts. Historical version-1
documents without a section and its count MUST remain valid; an unpaired
section or count is invalid.

#### Scenario: Counts agree with content

- **WHEN** a document is created from two accounts and a settings row
- **THEN** the manifest records `accounts: 2` and `settings: 1` and decoding succeeds

#### Scenario: Count mismatch is refused

- **WHEN** a document declares `accounts: 1` but carries two account objects
- **THEN** decoding fails with a validation error and no database write occurs

### Requirement: Backup documents are bounded and strictly validated

The codec MUST refuse any payload exceeding the configured byte, account,
provider-account or activation row bound, and MUST refuse unknown schema
names, unknown schema versions, fields outside the restorable allowlists
(including fields that exist on the ORM models), missing required columns,
duplicate payload account ids, provider identities or activation triples, and
values that do not match the declared column types or nullability.

#### Scenario: Out-of-bounds payload is refused

- **WHEN** a restore is invoked with a payload larger than the configured byte
  bound or more account rows than the configured account bound
- **THEN** decoding fails with a validation error before any database write

#### Scenario: Unknown field or bad value type is refused

- **WHEN** a payload carries an account field outside the restorable column
  allowlist or a status value the account status enum does not define
- **THEN** decoding fails with a validation error naming the field or path

### Requirement: Backup preserves ciphertext and excludes plaintext secrets

Export MUST serialize encrypted account/provider credential columns and binary
settings columns as base64 ciphertext wrappers without decryption. The codec
MUST refuse bare strings in binary columns. Activation rows contain only
identity and declared state, never credential material.

#### Scenario: Exported activation rows carry no base64 fields

- **WHEN** a document is created from a stored activation record
- **THEN** the activation row's fields are identity and declared-state values
  only, and none of them is a base64 wrapper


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
before any write. A backup carrying accounts or provider accounts without a
recorded fingerprint, or with a fingerprint that differs from the local key,
MUST be refused: the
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

Before applying, restore MUST snapshot all restorable account,
provider-account, provider-activation and settings columns. On apply or
verification failure, it MUST compensate by deleting inserted rows, restoring
updated rows from pre-images and reverting or removing the applied settings
row. The resulting database MUST match its pre-restore state. Rollback
failure MUST surface explicitly.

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

### Requirement: Restored Gemini grants require matching catalog evidence

A restore replacing the Gemini access grant or changing its exact Google subject SHALL invalidate the local inventory even if project and refresh timestamp are unchanged. An omitted subject on a Gemini row MUST restore as null. Verification rollback MUST reinstate the original evidence only if the matching synchronization is still current. Identical grants and subjects and unrelated accounts MUST retain their confirmations.

#### Scenario: An existing account receives a different Gemini grant

- **WHEN** a restore replaces the access credential within the same project and timestamp
- **THEN** the old inventory stops authorizing requests until fresh discovery
- **AND** a verification failure followed by compensation restores the original grant and its matching evidence

#### Scenario: Only the Gemini owner changes

- **WHEN** a restore adds, removes or changes the Google subject, including a change in case
- **THEN** the previous catalog stops authorizing requests in that transaction
- **AND** a repeated restore cannot reinstate it, while a change to email or display name alone preserves valid evidence

#### Scenario: Owner change is rolled back

- **WHEN** verification fails after replacing the subject
- **THEN** compensation restores the previous subject and its matching confirmation
- **AND** a newer catalog attempt cannot transfer its confirmation to the original owner

### Requirement: Restored projects require their own local model confirmation

Restoring a different or missing project for a provider account SHALL invalidate previous local model confirmation for that identity, even when the restored refresh time is identical. A compensating rollback MUST reinstate the prior project and its local confirmation together.

#### Scenario: A legacy or different project is restored

- **WHEN** a restore changes the project or omits the project on an existing account
- **THEN** the restored identity SHALL carry the new project or null and its old catalog SHALL be ineligible
- **AND** unrelated identities SHALL retain their evidence

#### Scenario: Verification fails after replacing a project

- **WHEN** verification fails and compensation succeeds
- **THEN** the original account and catalog evidence SHALL be usable under the original project

### Requirement: Restored provider access expiry belongs to the imported record

A version-1 restore SHALL apply the supplied access expiry or store null when the field is absent, on both insertion and replacement. Successful compensation SHALL restore the previous expiry together with the original project and grant. Restoring an account from another store MUST NOT transfer that store's model confirmations.

#### Scenario: An older document replaces an existing identity

- **WHEN** a provider record without access expiry or project replaces a row carrying both
- **THEN** the restored identity has null expiry and project, and the old project no longer qualifies for model selection
- **AND** retrying the import updates the same identity without adding a duplicate

#### Scenario: Verification fails after replacing an access expiry

- **WHEN** restore clears an omitted expiry and subsequent verification fails
- **THEN** successful rollback reinstates the previous expiry and project for that account

#### Scenario: A project is transferred between stores

- **WHEN** a Gemini record with an explicit expiry and project is restored into a new store with a matching encryption key
- **THEN** the new record retains that expiry and project, but the model remains unavailable until the target independently approves the project and confirms its catalog

### Requirement: Provider accounts restore by declared composite identity

Provider rows MUST use a registered provider key, non-empty account key,
declared lifecycle state and restorable metadata/credentials. Decode MUST reject
unknown providers/states, empty keys and duplicate `(provider_key, account_key)`
pairs. Restore MUST upsert only that identity, preserve unlisted rows and
ciphertext, and report created and updated identities.

#### Scenario: Existing identity is restored in place

- **WHEN** the payload provider and account key match an existing row
- **THEN** its metadata, state, credentials and refresh time are restored without creating a second row

#### Scenario: Unlisted provider account is untouched

- **WHEN** the target store holds a provider account absent from the payload
- **THEN** restore leaves that row unchanged

#### Scenario: Undeclared provider state is refused

- **WHEN** a provider row has an unknown provider key, empty account key or undeclared lifecycle state
- **THEN** decoding fails before any database write


### Requirement: Activation rows decode against the declared program surface

An activation payload row MUST use a registered provider key, a non-empty
account key, a program that provider declares, a declared activation state and
a unique `(provider_key, account_key, program)` triple. Decode MUST refuse an
undeclared combination before any database write.

#### Scenario: Undeclared program or state is refused before any write

- **WHEN** a payload activation carries the Antigravity promo under Gemini, an
  unknown provider key, an empty key or an undeclared activation state
- **THEN** decoding fails before any database write

### Requirement: Activation records restore under the provider account identity

Restore MUST upsert listed activation triples after their parent provider
accounts exist, preserve unlisted rows and report created/updated triples. If
the parent is absent from payload and target, restore MUST fail and compensate
all applied changes.

#### Scenario: Listed triple is restored in place and unlisted rows are untouched

- **WHEN** the payload carries one activation triple matching a stored row and
  the target store holds a second activation absent from the payload
- **THEN** the stored triple is updated in place, the unlisted activation is
  unchanged, and the result reports one updated and one absent triple

#### Scenario: Activation without a stored parent account is refused with rollback

- **WHEN** a payload activation references a provider account absent from both
  the payload and the target database
- **THEN** the restore fails, every applied change is rolled back, and the
  error names the missing parent identity only


### Requirement: Dashboard routes export and restore backups under preset-admin authorization

The dashboard MUST expose `GET /api/backup/export` and
`POST /api/backup/restore` as the only HTTP surface of the offline service,
which MUST keep making no network calls and starting no background work.
Both routes MUST require the dashboard session, preset-admin access,
dashboard admin access and dashboard write access. Export MUST answer with
the `BackupService.create_backup` document as an `application/json`
attachment carrying a generated safe filename and no-store cache headers.

#### Scenario: Export downloads a no-store attachment

- **WHEN** a preset admin with dashboard write access calls the export route
- **THEN** the response is an application/json attachment with a generated
  backup filename and no-store cache headers, and an audit event records the
  export with the document schema and manifest counts

#### Scenario: Non-admin or read-only principals are refused

- **WHEN** a principal without preset-admin access, without dashboard admin
  access, or without dashboard write access calls either route
- **THEN** the request is refused with the permission dashboard envelope and
  no backup audit event is written

### Requirement: Restore failures answer safe envelopes without payload leakage

Restore MUST read its JSON body under the codec byte bound and MUST refuse
payloads the service rejects — validation failures and encryption-key
mismatches before any write, restore failures after compensating rollback —
with fixed dashboard error envelopes that carry no exception internals,
field paths or payload contents. No backup route MAY log or echo payload
contents or credential material.

#### Scenario: Invalid or foreign-key payload is refused safely

- **WHEN** a restore body is malformed, fails codec validation, or records a
  different encryption key fingerprint
- **THEN** the route answers a fixed dashboard error message without
  exception internals, the database is unchanged, and no restore audit event
  is written

#### Scenario: Oversized payload is bounded before any write

- **WHEN** a restore request body exceeds the ingress body limit or the
  route byte bound
- **THEN** the request is refused with the payload-too-large envelope before
  any database write

### Requirement: Dashboard distinguishes rollback failure from completed rollback

If restore fails and compensation also fails, `POST /api/backup/restore` MUST return HTTP 409 with code `backup_rollback_failed` and a fixed warning to inspect the database for partial changes. The dashboard MUST invalidate settings, account-selection and upstream-route caches and MUST NOT record restore success. A completed rollback MUST retain HTTP 409 `backup_restore_failed`.

#### Scenario: Compensation cannot restore an updated row

- **GIVEN** a restore has already committed changes and verification fails
- **WHEN** writing the previous values fails during rollback
- **THEN** the operator sees `backup_rollback_failed` and a manual inspection instruction without exception or backup data
- **AND** subsequent reads refresh the affected caches and the restore produces no success audit event

#### Scenario: Compensation succeeds after verification fails

- **WHEN** verification fails and compensation restores the previous values
- **THEN** the dashboard reports `backup_restore_failed` and confirms the rollback
- **AND** the database matches its pre-restore state and no success audit event is recorded

#### Scenario: An earlier deletion was waiting for background processing

- **GIVEN** a previously exported account was subsequently marked for deletion
- **WHEN** importing the earlier backup fails verification and compensation succeeds
- **THEN** the original deletion timestamp and history choice survive and the account remains absent from exports

### Requirement: Restore refreshes caches and audits identity and counts only

After a successful restore, the route MUST invalidate the settings cache and
the account-selection cache, together with the upstream route cache whose
inputs the restored settings row carries, through the shared cache
invalidation mechanisms before responding. Export and restore MUST each
write one audit event whose actor, target and details carry identity and
counts only; responses, audit records and logs MUST NOT contain payload
contents, plaintext credentials or stored ciphertext.

#### Scenario: Restore drops stale caches

- **WHEN** a restore changes settings that a warmed settings cache would
  keep serving within its TTL
- **THEN** a settings read after the restore observes the restored values
  and the account-selection cache generation has advanced

#### Scenario: Audit records carry identity and counts only

- **WHEN** export and restore succeed
- **THEN** each audit row records the actor, the dashboard target and
  section counts, with no payload contents or credential material