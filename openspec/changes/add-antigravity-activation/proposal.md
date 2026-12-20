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
- **Deterministic tests**: verdict, probe and onboarding coverage with fake
  HTTP responses, and service coverage on throwaway in-memory and
  file-based SQLite stores. No network, no live accounts.

Not in this change: promo redemption or lifecycle changes (tracked in the
parallel `add-antigravity-promo-activation` change), OAuth flows, request
routing or serving, and dashboard/API surface.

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
  `app/modules/account_providers/repository.py` (guarded metadata write).
- Tests: `tests/unit/test_antigravity.py` (verdict + probe),
  `tests/unit/test_antigravity_account_activation.py` (new),
  `tests/unit/test_account_provider_repository.py` (metadata write),
  `tests/unit/test_account_providers.py` (descriptor surface).
- OpenSpec: `openspec/changes/add-antigravity-activation/` (new) and the
  canonical `antigravity-account-activation` capability (synced with the
  onboarding behavior in this increment).
- No settings, no schema migration (the activation store already persists
  programs), no dashboard-visible surface, no routing changes.
