## Why

The `account-providers` framework landed as a pure domain layer with an
explicit non-goal: persistence. Roadmap provider integrations (Grok, Cursor,
Gemini, Antigravity, GitHub Copilot) each need one durable place to keep their
accounts' credentials and lifecycle state, scoped to the (provider key,
opaque account key) pair the domain already defines. Without a store, every
provider integration would invent its own table and its own secret handling.

## What Changes

- **New table `provider_accounts`**: one row per (provider key, opaque
  account key); the pair is the primary key, so it is unique by construction.
- **Encrypted credentials only**: access, refresh, and optional id tokens are
  stored as `TokenEncryptor` ciphertext in `*_encrypted` binary columns. No
  plaintext secret column exists anywhere on the table.
- **Optional identity metadata**: `email`, `display_name`, and an opaque
  provider-side `identity_subject`, all nullable -- the account key remains
  the identity.
- **Durable lifecycle state**: `state` stores declared
  `ProviderAccountState` values (`active`, `paused`, `reauth_required`,
  `banned`, `retired`); `last_refresh` records the last token refresh.
- **New repository** `app/modules/account_providers/repository.py`:
  upsert/get/list/delete plus the domain mapping -- snapshots in, rows out,
  stored states mapped back onto the domain enum, undeclared values and
  unknown provider keys rejected with safe errors.
- **One Alembic revision** `20261220_050000_add_provider_accounts` on top of
  the current head, with guarded upgrade and drop-table downgrade.
- **Durable activation records** `provider_activations`: one row per
  (provider key, account key, program) under the account row's identity,
  added by revision `20261220_060000_add_provider_activations` with a
  composite foreign key onto `provider_accounts` whose deletion cascades.
  Activation rows carry declared `ProviderActivationState` values only --
  no credential column exists on the table -- and never read or write the
  parent account's lifecycle state. The first durable program is the
  explicitly requested Antigravity promo; Gemini declares no activation
  programs and stays independent.
- **New repository** `app/modules/account_providers/activations.py`:
  get/list/set_state over the activation triple with frozen-graph
  enforcement (same-state idempotence, undeclared moves refused before any
  write), unknown-provider and undeclared-program refusal, and fail-closed
  reads of undeclared stored values.

Not in this change: routing or account-selection integration, provider
clients, upstream activation calls, API/dashboard surfaces, new `CODEX_LB_*`
settings. The stores are written and read only through their repositories
until a provider integration change wires them in.

## Capabilities

### New Capabilities

- (none -- the `account-providers` capability is extended)

### Modified Capabilities

- `account-providers`: adds the persistence requirements (provider-keyed
  records, encrypted-at-rest credentials, safe domain state mapping, and the
  store's exclusion from routing) to the existing capability.

## Impact

- Code: `app/db/models.py` (new `ProviderAccount` and `ProviderActivation`
  models), `app/modules/account_providers/repository.py` (new),
  `app/modules/account_providers/activations.py` (new),
  `app/db/alembic/versions/20261220_050000_add_provider_accounts.py` (new),
  `app/db/alembic/versions/20261220_060000_add_provider_activations.py`
  (new).
- Tests: `tests/unit/test_account_provider_repository.py` (new),
  `tests/unit/test_account_provider_activation_repository.py` (new),
  `tests/integration/test_provider_accounts_migration.py` (new).
- OpenSpec: `openspec/changes/add-provider-account-store/` (new).
- Migration: two chained revisions above
  `20261219_000000_scale_api_key_credit_counters`, each additive (create
  table) with a guarded upgrade; downgrade drops the activations table, then
  the accounts table, with their stored rows.
- No edits to existing domain files, no settings, no dashboard-visible
  surface.
