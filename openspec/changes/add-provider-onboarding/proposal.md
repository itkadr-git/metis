## Why

The `account-providers` capability now has typed providers, a declared
lifecycle graph, and a durable encrypted store -- but no deliberate path
that turns "here is one upstream account's identity and credentials" into
a store record. Roadmap provider integrations (Gemini OAuth, Antigravity
auth, Copilot device flow, Grok, Cursor) each need the same three guarantees
at import time: lifecycle moves must follow the declared graph (a banned
account must never be reactivated by a reimport), reimports must be
idempotent per identity, and duplicate provider-side subjects must not
silently fork one identity into two records. Without one service seam, every
provider integration would re-decide these rules ad hoc.

## What Changes

- **New service** `app/modules/account_providers/onboarding.py`:
  `ProviderAccountOnboardingService.onboard_account()` over the existing
  `ProviderAccountRepository`, same default registry seam. No routes, no
  dashboard surface, no routing or account-selection reads.
- **Typed import payload** `ProviderAccountImport`: provider key, opaque
  account key, optional email / display name / provider-side
  `identity_subject`, and access / refresh / optional id token values.
  Token fields are excluded from `repr`; payload validation fails fast on
  an empty identity or empty/whitespace credential values with errors
  naming only the provider key and the credential role.
- **Deliberate lifecycle resolution** through the declared transition
  graph: a first import lands `active`; `active` and `paused` records keep
  their stored state (token freshness never silently resumes a pause);
  `reauth_required` recovers to `active` along its declared transition;
  `banned` and `retired` refuse the import before any write, leaving the
  stored row untouched.
- **Idempotent reimport**: onboarding an existing (provider, account key)
  identity updates that one row in place and reports `created=False` plus
  the previous lifecycle state.
- **Duplicate identity rule**: at most one account key per provider may
  carry a given `identity_subject`; a second claim is refused with an error
  naming only the provider key and the conflicting account keys. The same
  subject under a different provider stays two independent records; imports
  without a subject never conflict.
- **No plaintext surfaces**: credentials persist only as repository
  ciphertext, and the result (`OnboardedProviderAccount`) and every
  onboarding error carry identity and lifecycle facts only.

Not in this change: HTTP/dashboard/CLI surfaces or DI wiring, provider
clients and upstream calls, routing or account-selection integration,
activation-program persistence, new `CODEX_LB_*` settings, and schema
changes (the `provider_accounts` table already exists).

## Capabilities

### New Capabilities

- (none -- the `account-providers` capability is extended)

### Modified Capabilities

- `account-providers`: adds the onboarding requirements (deliberate
  lifecycle-aware import over the store, idempotent reimport, per-provider
  identity-subject uniqueness, and plaintext-free payload/result/error
  surfaces) on top of the existing store requirements.

## Impact

- Code: `app/modules/account_providers/onboarding.py` (new).
- Tests: `tests/unit/test_account_provider_onboarding.py` (new), isolated
  real-database unit coverage per test.
- OpenSpec: `openspec/changes/add-provider-onboarding/` (new).
- No edits to existing files, no migration, no settings, no
  dashboard-visible surface.
