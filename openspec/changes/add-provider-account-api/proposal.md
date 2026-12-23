## Why

The `account-providers` capability has a durable encrypted store and a
lifecycle-aware onboarding service, but neither has an HTTP surface: the
product cannot list stored provider accounts, onboard one account, or
remove one, except through code. Roadmap provider integrations and the
dashboard need an operator-facing seam that keeps the existing guarantees
(ciphertext-only persistence, fail-closed lifecycle, safe errors) intact
over HTTP.

## What Changes

- **New module surface** `app/modules/account_providers/api.py`: router
  `/api/provider-accounts` over the existing `ProviderAccountRepository`
  and `ProviderAccountOnboardingService`, registered in `app/main.py`
  behind the preset-admin gate exactly like the autologin router.
- **List** `GET /api/provider-accounts` with an optional `provider` query
  filter; dashboard admin access required. Rows render identity
  (provider key, account key), optional metadata (email, display name,
  identity subject), lifecycle state, and timestamps only.
- **Onboard/import** `POST /api/provider-accounts/onboard`: one account
  per call; dashboard admin + write access; forwards identity, optional
  metadata and credential values to the onboarding service and answers
  the stored view plus `created` and the previous lifecycle state.
- **Delete** `DELETE /api/provider-accounts/{provider}/{account_key}`:
  explicit and idempotent; dashboard admin + write access; removes
  exactly one (provider, account key) pair and reports `deleted` or
  `absent` -- deletion never reports an error for an absent pair.
- **State transition** `POST
  /api/provider-accounts/{provider}/{account_key}/state`: one explicit,
  graph-bounded lifecycle move per call over the frozen declared graph
  (pause, resume, declared reauth and terminal moves); dashboard admin +
  write access; the request carries a target state only -- no credential
  field -- so no token is accepted, echoed, or rewritten; a same-state
  request is an idempotent no-op, an undeclared move answers 409 with
  nothing written, an unknown provider and a missing record answer 404,
  and the store write touches the lifecycle state column only.
- **Safe envelopes**: framework errors map to dashboard envelopes carrying
  only provider keys, account keys and state names (unknown provider 404,
  duplicate identity 409, state-transition refusal 409, incomplete
  credentials 400); validation failures answer the generic 422 envelope
  that never echoes field values. No response schema has a token field.
- **Audit**: each successful or completed mutation writes one audit event
  (`provider_account_onboarded`, `provider_account_deleted`,
  `provider_account_state_changed`) with the
  dashboard actor, a `provider_account` target, and identity/lifecycle
  details only; refusals before a mutation write none.

Not in this change: OAuth flows and provider clients, routing or
account-selection integration, backup/restore, any frontend, new
`CODEX_LB_*` settings, and schema changes (the `provider_accounts` table
already exists).

## Capabilities

### New Capabilities

- (none -- the `account-providers` capability is extended)

### Modified Capabilities

- `account-providers`: adds the dashboard HTTP-surface requirements
  (admin-gated list with provider filter, onboard/import and idempotent
  delete behind admin + write access, credential-free responses and
  envelopes, mutation audit) on top of the existing store and onboarding
  requirements.

## Impact

- Code: `app/modules/account_providers/api.py` (new),
  `app/modules/account_providers/schemas.py` (new), `app/main.py`
  (router registration only).
- Tests: `tests/integration/test_provider_accounts_api.py` (new),
  route-level coverage on the shared real-database test application.
- OpenSpec: `openspec/changes/add-provider-account-api/` (new), canonical
  `openspec/specs/account-providers/spec.md` extended with the synced
  surface requirements.
- No migration, no settings change, no edits to provider clients, the
  repository, onboarding, autologin, accounts, or backup modules.
