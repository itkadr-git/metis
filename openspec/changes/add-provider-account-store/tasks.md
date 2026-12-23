# Tasks

## 1. Model and migration

- [x] Add the `ProviderAccount` model to `app/db/models.py` with the
      (provider_key, account_key) composite primary key, optional identity
      metadata, encrypted token columns, lifecycle `state`, `last_refresh`,
      and `created_at`/`updated_at` timestamps.
- [x] Add Alembic revision `20261220_050000_add_provider_accounts` above
      `20261219_000000_scale_api_key_credit_counters` with guarded create on
      upgrade and drop on downgrade; single head; topology checks pass.
- [x] Add the `ProviderActivation` model to `app/db/models.py` with the
      (provider_key, account_key, program) composite primary key, the
      composite foreign key onto `provider_accounts` with
      `ON DELETE CASCADE`, declared activation `state`, and
      `created_at`/`updated_at` timestamps; no credential column.
- [x] Add Alembic revision `20261220_060000_add_provider_activations` above
      `20261220_050000_add_provider_accounts` with guarded create on upgrade
      and drop on downgrade; single head; topology checks pass.

## 2. Repository

- [x] Add `app/modules/account_providers/repository.py` with upsert/get/list
      and explicit delete over the (provider, account) identity.
- [x] Encrypt access/refresh/id tokens at the write path via `TokenEncryptor`;
      expose decryption only through `decrypt_credentials`.
- [x] Map stored rows back onto `ProviderAccountSnapshot` and the lifecycle
      enum; fail closed on undeclared stored states and unknown provider keys
      with `AccountProviderError`/`UnknownProviderError`.
- [x] Add `app/modules/account_providers/activations.py` with
      get/list/set_state over the activation triple, declared-graph
      enforcement (same-state idempotence, undeclared moves refused before
      any write), implicit `not_activated` for a missing record, and
      unknown-provider / undeclared-program refusal.

## 3. Tests

- [x] Unit: `tests/unit/test_account_provider_repository.py` covers upsert
      insert/replace, per-provider isolation, list ordering and filtering,
      explicit deletion, unknown-provider and undeclared-state errors,
      optional id token, timestamps, and plaintext-free storage.
- [x] Unit: `tests/unit/test_account_provider_activation_repository.py`
      covers implicit `not_activated` reads, declared transition round trips,
      same-state idempotence, undeclared-move refusals that write nothing,
      unknown-provider and undeclared-program refusal (Antigravity promo only
      on Antigravity), activation/lifecycle independence, delete cascade,
      foreign-key refusal of dangling rows, and fail-closed undeclared stored
      states.
- [x] Integration: `tests/integration/test_provider_accounts_migration.py`
      proves upgrade/downgrade round trips, guarded re-upgrade, the composite
      foreign key with its cascade, and the single-head path on a throwaway
      database.

## 4. Verification

- [x] `ruff check` and `ruff format --check` clean on all touched files.
- [x] `ty check` clean.
- [x] Migration topology check (`scripts/check_migration_topology.py`) clean.
- [x] `codex-lb-db upgrade head` + `codex-lb-db check` (policy + schema
      drift) on a throwaway SQLite database.
- [x] Repository and migration tests pass with a throwaway test database URL.
- [x] Add optional access-expiry/provider-project metadata through migration,
      onboarding, serving lease and backward-compatible backup, with replacement
      and legacy-row regression coverage.
