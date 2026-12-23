## Why

The provider-account framework treats a refresh token as mandatory for every
upstream provider: `ProviderAccountImport` refuses an import without one and
the `provider_accounts.refresh_token_encrypted` column is `NOT NULL`. Two
roadmap integrations cannot satisfy that contract: Cursor's
`exchange_user_api_key` turns a Cursor API key into a short-lived access
token and returns no refresh token, and the GitHub Copilot device flow yields
a durable `ghu_` user token with refresh fields reserved for a future
behavior. Without a provider-aware credential profile, onboarding such
accounts is impossible without inventing sentinel credentials.

## What Changes

- **Typed credential profile on the descriptor**: `ProviderDescriptor`
  carries an immutable `refresh_required` flag, `True` by default.
  `cursor` and `github_copilot` declare `False`; every other provider keeps
  the required profile.
- **Onboarding honors the profile**: `ProviderAccountImport` accepts an
  absent/`None` refresh token. The refresh value is required -- and must be
  non-blank -- only when the provider's descriptor requires it; a present-
  but-blank refresh token is refused for every provider, so no empty string
  ever reaches the store.
- **Store accepts a NULL refresh**: `ProviderAccountRepository.upsert`
  accepts an optional refresh token, stores NULL as ciphertext-column NULL,
  and `ProviderAccountCredentials` reports `refresh_token` as `str | None`.
- **Schema migration**: a new single-head Alembic revision on top of
  `20261220_070000_add_provider_account_credential_metadata` makes
  `provider_accounts.refresh_token_encrypted` nullable on SQLite and
  PostgreSQL through the project's `batch_alter_table` convention, with
  downgrade restoring `NOT NULL`. Existing rows keep their ciphertext.
- **Backup/restore compatibility**: legacy backup documents with non-NULL
  refresh ciphertext restore unchanged, and documents carrying a NULL
  provider-account refresh decode and restore to a NULL column.
- **HTTP surface request shape**: the dashboard onboard request accepts an
  optional refresh token and forwards it to the onboarding service, which
  applies the provider's credential profile. Response schemas are unchanged.

Not in this change: Cursor or Copilot exchange clients and onboarding UI,
request serving, routing, selection, refresh schedulers, Antigravity
activation services, `model_sources` -- untouched.

## Capabilities

### New Capabilities

- (none)

### Modified Capabilities

- `account-providers`: descriptors declare a refresh-token credential
  profile; the store, onboarding validation and HTTP onboard request accept
  a profile-gated absent refresh token stored as NULL.

## Impact

- Code: `app/modules/account_providers/descriptors.py`, `onboarding.py`,
  `repository.py`, `schemas.py`; `app/db/models.py`; new Alembic revision;
  backup codec validated as-is.
- Tests: credential-profile matrix, optional/null storage, required-provider
  refusal, migration up/down with existing rows, backup legacy/NULL
  documents.
- OpenSpec: this change folder; canonical `account-providers` spec synced.
