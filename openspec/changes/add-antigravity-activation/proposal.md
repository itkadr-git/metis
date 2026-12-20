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
  `ProviderActivationRepository` only when the verdict is confirmed and the
  catalog probe works. Every refusal (missing account, unproven verdict,
  empty catalog, probe failure, activation-graph refusal) and the idempotent
  already-activated fast path are typed outcomes that write nothing.
- **Deterministic tests**: verdict and probe coverage with fake HTTP
  responses, and service coverage on a throwaway in-memory SQLite store. No
  network, no live accounts.

Not in this change: `onboardUser` mutations (a missing project refuses the
activation instead of provisioning one), promo activation or lifecycle
changes, OAuth flows, request routing or serving, dashboard/API surface, and
canonical spec edits -- the OpenSpec capability sync is a separate step after
the parallel provider work lands.

## Capabilities

### New Capabilities

- `antigravity-account-activation`: the proof-gated account-activation
  increment -- the separate activation program, the typed eligibility
  verdict, the probe/service evidence chain, and the store-write boundaries.

### Modified Capabilities

- (none; canonical specs are synced later, not in this change)

## Impact

- Code: `app/core/clients/antigravity.py` (eligibility verdict),
  `app/modules/account_providers/descriptors.py` (new program),
  `app/modules/account_providers/antigravity_activation.py` (new).
- Tests: `tests/unit/test_antigravity.py` (verdict + probe),
  `tests/unit/test_antigravity_account_activation.py` (new),
  `tests/unit/test_account_providers.py` (descriptor surface).
- OpenSpec: `openspec/changes/add-antigravity-activation/` (new).
- No settings, no schema migration (the activation store already persists
  programs), no dashboard-visible surface, no routing changes.
