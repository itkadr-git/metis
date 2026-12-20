# Tasks

## 1. Model and migration

- [x] Add the `ProviderAccount` model to `app/db/models.py` with the
      (provider_key, account_key) composite primary key, optional identity
      metadata, encrypted token columns, lifecycle `state`, `last_refresh`,
      and `created_at`/`updated_at` timestamps.
- [x] Add Alembic revision `20261220_050000_add_provider_accounts` above
      `20261219_000000_scale_api_key_credit_counters` with guarded create on
      upgrade and drop on downgrade; single head; topology checks pass.

## 2. Repository

- [x] Add `app/modules/account_providers/repository.py` with upsert/get/list
      and explicit delete over the (provider, account) identity.
- [x] Encrypt access/refresh/id tokens at the write path via `TokenEncryptor`;
      expose decryption only through `decrypt_credentials`.
- [x] Map stored rows back onto `ProviderAccountSnapshot` and the lifecycle
      enum; fail closed on undeclared stored states and unknown provider keys
      with `AccountProviderError`/`UnknownProviderError`.

## 3. Tests

- [x] Unit: `tests/unit/test_account_provider_repository.py` covers upsert
      insert/replace, per-provider isolation, list ordering and filtering,
      explicit deletion, unknown-provider and undeclared-state errors,
      optional id token, timestamps, and plaintext-free storage.
- [x] Integration: `tests/integration/test_provider_accounts_migration.py`
      proves upgrade/downgrade round trip, guarded re-upgrade, and the
      single-head path on a throwaway database.

## 4. Verification

- [x] `ruff check` and `ruff format --check` clean on all touched files.
- [x] `ty check` clean.
- [x] Migration topology check (`scripts/check_migration_topology.py`) clean.
- [x] `codex-lb-db upgrade head` + `codex-lb-db check` (policy + schema
      drift) on a throwaway SQLite database.
- [x] Repository and migration tests pass with a throwaway test database URL.
