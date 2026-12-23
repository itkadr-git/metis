## Why

The account-provider framework tracks activation programs per account, but the
only declared Antigravity program is the promo -- a record-level axis with no
upstream integration. Nothing can prove that a stored Antigravity account is
actually eligible upstream, and nothing can activate the account itself as a
result. Metis 1.26 needs a separate, proof-gated account activation so later
serving work can rely on a verified activation state instead of the promo
record.

## What Changes

- **New activation program** `ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION`
  (`antigravity_account_activation`) declared on the Antigravity provider only,
  alongside the untouched `ANTIGRAVITY_PROMO`. The two programs stay separate:
  one is not a step toward the other, and activating the account program never
  writes the promo axis or vice versa.
- **Typed eligibility verdict on `loadCodeAssist`**: the client result gains
  `eligibility` (`AntigravityEligibilityVerdict`: `confirmed`,
  `missing_project`, `ineligible`, `unknown`) plus an allowlisted
  `denial_reason`, derived only from explicit upstream evidence pinned from the
  published `router-for-me/CLIProxyAPI` `login_eligibility.go` validator: the
  `projectValidationError` marker, the `ineligibleTiers` rejection block
  (with the known denial-reason allowlist, including
  `VALIDATION_REQUIRED`), well-formed `paidTier`/`currentTier` ids and default
  `allowedTiers` entries, and the normalized quota project. The `free-tier`
  fallback in `default_tier` is a tier-resolution convenience and is never
  eligibility proof: a response without explicit tier evidence is `unknown`.
- **Narrow activation probe/service**
  `app/modules/account_providers/antigravity_activation.py`: the probe reads
  the stored account's decrypted credentials, runs `loadCodeAssist`, then --
  only on a confirmed verdict -- `fetchAvailableModels` (the catalog must be
  non-empty), and `retrieveUserQuotaSummary` only when the caller demands the
  stricter check. The service moves
  `antigravity_account_activation` to `activated` through
  `ProviderActivationRepository` only when the proof chain holds. Every
  refusal (missing account, unproven verdict, empty catalog, probe failure,
  activation-graph refusal) and the idempotent already-activated fast path
  are typed outcomes.
- **One-shot `onboardUser` behind a durable `pending`**: an eligible account
  whose verdict is `missing_project` first moves the activation record
  durably to `pending`, then POSTs `onboardUser` exactly once with the
  explicitly named eligibility tier (`eligibility_tier_id` added to the
  `loadCodeAssist` result). The provisioned project is not trusted on its
  own: a verify probe re-runs `loadCodeAssist` against that project plus the
  catalog and must re-prove project, eligibility and a non-empty catalog
  before the record moves on. A completed LRO without a project, a timeout
  and every other ambiguous outcome stay `pending`; a definite upstream
  refusal (rejected grant, ToS violation, HTTP 4xx, equivalent RPC status)
  returns the typed `onboard_refused` failure and moves the record to
  `failed` through the declared graph.
- **Probe-first reconciliation and single-flight**: records that are already
  `pending` or `failed` reconcile with probes only and never POST again;
  activation calls are single-flight per (account, program) within the
  process, so repeat or concurrent calls -- including through separate
  service instances -- can never fire a second onboarding POST.
- **Guarded metadata stamp**: the proven `provider_project_id` is persisted
  through a new conditional repository write
  (`ProviderAccountRepository.set_provider_project_id_if_unchanged`) that
  applies only while the row still holds the credential ciphertext the
  probes ran against, touches only the project column, and refuses a fresher
  reimport -- whose project and `access_expires_at` then stay exactly as
  reimported (`reimport_superseded`, nothing activates on stale evidence).
- **Operator activation API** on the dashboard account surface:
  `POST /api/provider-accounts/antigravity/activation/{account_key}` runs
  the real `AntigravityAccountActivationService.activate(account_key)`
  behind dashboard admin+write access with request-scoped repositories and
  injected probe/onboarding seams. The response renders the typed outcome,
  `changed`, the allowlisted denial reason and the catalog count only; a
  missing account answers the safe 404 envelope without a write or audit
  event, a move the declared activation graph refuses answers the safe 409
  envelope, and every other typed refusal renders as its typed outcome with
  `changed=false` -- never rewritten into a success. Each completed request
  writes one audit event naming the principal identity and the outcome and
  changed facts only.
- **Dashboard activation action** (frontend): the accounts table gains an
  explicit, write-gated `Activate Antigravity` action on Antigravity rows
  only. It invokes the operator API only on the operator click, keeps busy
  state per row, refreshes the activation badges through the shared
  provider-account invalidation, and presents `activated`/`already_activated`
  as the only successes -- typed pending/refusal outcomes and safe error
  envelopes never render as success.
- **Deterministic tests**: verdict, probe and onboarding coverage with fake
  HTTP responses, service coverage on throwaway in-memory and file-based
  SQLite stores, and route-level coverage on the real route, database and
  service with injected probe/onboarding seams. No network, no live
  accounts.

Not in this change: promo redemption or lifecycle changes (tracked in the
parallel `add-antigravity-promo-activation` change), OAuth flows, request
routing or serving, and any frontend.

## Capabilities

### New Capabilities

- `antigravity-account-activation`: the proof-gated account-activation
  increment -- the separate activation program, the typed eligibility
  verdict, the probe/service evidence chain, and the store-write boundaries.

### Modified Capabilities

- (none; canonical specs are synced later, not in this change)

## Impact

- Code: `app/core/clients/antigravity.py` (eligibility verdict +
  eligibility tier), `app/modules/account_providers/descriptors.py` (new
  program), `app/modules/account_providers/antigravity_activation.py` (new),
  `app/modules/account_providers/repository.py` (guarded metadata write),
  `app/modules/account_providers/api.py` (operator activation route +
  probe/onboarding seams), `app/modules/account_providers/schemas.py`
  (activation response model).
- Frontend: `frontend/src/features/provider-accounts/schemas.ts` (outcome
  types and response schemas), `frontend/src/features/provider-accounts/api.ts`
  (activation call), `frontend/src/features/provider-accounts/hooks/use-antigravity-actions.ts`
  (new), `frontend/src/features/provider-accounts/components/provider-accounts-section.tsx`
  (row action wiring).
- Tests: `frontend/src/features/provider-accounts/components/provider-accounts-antigravity-activation.test.tsx`
  (new row-action component coverage), `tests/unit/test_antigravity.py` (verdict + probe),
  `tests/unit/test_antigravity_account_activation.py` (new),
  `tests/unit/test_account_provider_repository.py` (metadata write),
  `tests/unit/test_account_providers.py` (descriptor surface),
  `tests/integration/test_provider_accounts_activation_api.py` (new).
- OpenSpec: `openspec/changes/add-antigravity-activation/` (new) and the
  canonical `antigravity-account-activation` capability (synced with the
  onboarding and operator-API behavior in this increment).
- No settings, no schema migration (the activation store already persists
  programs), no routing changes.
