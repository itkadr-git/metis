## 1. Descriptor and domain

- [x] 1.1 Add the immutable `refresh_required: bool = True` field to
  `ProviderDescriptor`; declare `False` on `CURSOR_PROVIDER` and
  `GITHUB_COPILOT_PROVIDER`, keeping every other provider on the default.
- [x] 1.2 Make `ProviderAccountImport.refresh_token` optional
  (`str | None = None`): the payload refuses a blank refresh token for every
  provider and refuses an absent refresh token only when the provider's
  descriptor requires it, preserving the safe role-naming errors and the
  `repr` exclusion of credential fields.
- [x] 1.3 Thread the profile through `ProviderAccountOnboardingService` so
  the registry-resolved descriptor decides the refresh requirement before
  any write.

## 2. Store and schema

- [x] 2.1 Accept an optional refresh token in `ProviderAccountRepository.upsert`
  (encrypt only when present) and report `refresh_token: str | None` on
  `ProviderAccountCredentials`; keep ciphertext-only persistence.
- [x] 2.2 Change `ProviderAccount.refresh_token_encrypted` to
  `Mapped[bytes | None]` with `nullable=True`.
- [x] 2.3 Add the single-head Alembic revision on top of
  `20261220_070000_add_provider_account_credential_metadata` making
  `provider_accounts.refresh_token_encrypted` nullable via
  `op.batch_alter_table`, with the downgrade restoring `NOT NULL`.
- [x] 2.4 Keep the dashboard onboard request schema credential-safe while
  making `refresh_token` optional in the request body; response schemas stay
  unchanged, and the route forwards the value (or `None`) verbatim.

## 3. Backup compatibility

- [x] 3.1 Confirm the backup codec derives provider-account required fields
  from mapper nullability so legacy (refresh present) documents keep
  decoding and NULL-refresh documents decode and restore.

## 4. Tests

- [x] 4.1 Descriptor profile matrix: every declared provider reports its
  declared profile; cursor and github_copilot are the only optional ones.
- [x] 4.2 Onboarding profile matrix: a profile-optional provider accepts an
  absent refresh token (stored NULL, decrypted as `None`) and refuses a
  blank one; a required provider refuses both absent and blank; reimport and
  lifecycle outcomes unchanged.
- [x] 4.3 Repository optional/null storage: upsert without refresh stores a
  NULL column, decrypts as `None`, and a later upsert with a refresh value
  replaces NULL in place.
- [x] 4.4 Migration up/down: existing rows keep ciphertext through the
  nullable upgrade; the column is nullable at head and `NOT NULL` again
  after downgrade; single-head assertion updated.
- [x] 4.5 Backup legacy/null: a legacy document (refresh always present)
  decodes and restores unchanged; a NULL provider-account refresh decodes
  and restores to a NULL column.
- [x] 4.6 HTTP surface: an onboard request without a refresh token lands a
  NULL-refresh record for a profile-optional provider and a safe error for a
  required provider; responses keep their shape.

## 5. Verification

- [x] 5.1 Run the focused unit/integration suites, Ruff check/format,
  `ty check`, and `scripts/check_migration_topology.py`.
- [x] 5.2 Validate the change and the canonical `account-providers` spec in
  OpenSpec strict mode.
