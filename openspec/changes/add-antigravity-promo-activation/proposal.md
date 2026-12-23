## Why

The `antigravity_promo` activation program is declared on the Antigravity
provider but has no workflow: nothing starts a redemption, nothing records
that an operator verified a Google One AI membership, and nothing can move
the promo record to `activated`. Metis 1.26 needs an operator-assisted,
two-factor promo workflow so a human purchase in Google's official UI and a
probe-proven Antigravity entitlement together produce one durable activation
-- without touching the separate `antigravity_account_activation` work that
is landing in parallel.

## What Changes

- **Operator-assisted service** `app/modules/account_providers/antigravity_promo.py`
  with exactly two steps over the stored promo record:
  - `start` moves `antigravity_promo` to `pending` through
    `ProviderActivationRepository` and returns exactly one external
    reference: the official Google One plans URL
    (`https://one.google.com/about/google-ai-plans/`). No upstream call, no
    constructed or localized URL variant.
  - `complete` requires an explicit typed operator confirmation
    (`AntigravityPromoConfirmation`) pinning this program, this account and a
    named operator, plus an optional campaign reference that is echoed on
    the result and never stored. It then proves the effective Antigravity
    entitlement through the injected probe seam (by default the existing
    `probe_antigravity_account`): a confirmed eligibility verdict plus a
    non-empty catalog. Only both facts move the record to `activated`.
- **Entitlement pending without re-redemption**: when the operator-confirmed
  membership stands but the entitlement has not appeared upstream (an
  unconfirmed verdict, or a confirmed verdict with an empty catalog), the
  outcome is `entitlement_pending` and the record stays `pending` -- no new
  plans URL, no `failed` write, no second redemption demanded; the operator
  completes again later.
- **Typed refusals everywhere**: absent/mismatched confirmation
  (`confirmation_refused`), a promo never started (`promo_not_started`),
  missing account (`account_missing`), probe failure (`probe_failed`),
  already-activated fast path (`already_activated`) and a graph-refused move
  (`activation_graph_refused`) all write nothing and stay credential-safe.
- **Operator API on the existing account_providers router**:
  `POST /api/provider-accounts/antigravity/promo/{account_key}/start` and
  `.../complete` behind dashboard admin and write access. The complete body
  must carry an explicit `confirmed: true` plus an optional campaign
  reference; the operator identity comes from the authenticated dashboard
  principal (username, then actor, then the fixed implicit-admin identity)
  and the account from the URL path -- no client-supplied operator, account
  or program value is trusted. Responses carry outcome, changed, the
  official plans URL, the echoed campaign reference, the allowlisted denial
  reason and the catalog count only; no project id, token, raw upstream or
  payment field. Each request that produces a typed outcome writes exactly
  one audit event with identity and outcome facts only.
- **Dashboard promo dialog** (frontend): the accounts table gains an
  explicit, write-gated `Activate promo tariff` action on Antigravity rows
  that opens a dialog running the two steps only on operator actions. Start
  renders the official plans URL from the start response as an external
  link; the operator explicitly confirms the promo for the current account
  (optional bounded campaign reference) before complete fires with
  `confirmed: true`; `activated`/`already_activated` are the only successes;
  `entitlement_pending` keeps the dialog pending with the URL visible and
  re-completion allowed without a new start. No popup without a user action
  and no cookie or payment material is stored.
- **Deterministic tests** on a throwaway file SQLite store with a fake probe
  seam: start/pending, both-factors success, missing and mismatched
  confirmations, entitlement pending, repeat idempotence, and the isolation
  of the account-activation program, the lifecycle axis and Gemini.
- **Route-level integration tests** driving the real promo routes over the
  real database with an injected probe: start pending, both-factors
  completion, missing confirmation, entitlement pending, idempotent
  repeats, admin/write denial, one audit event per request, and no secret
  leakage in responses, logs or audit rows.

Not in this change: browser automation or any payments/redemption endpoint
calls, onboarding service changes or proxy routing, changes
to `antigravity_activation.py` or the account-activation program, lifecycle
changes, canonical spec edits -- the capability sync stays a separate step.

## Capabilities

### New Capabilities

- `antigravity-promo-activation`: the operator-assisted, two-factor promo
  workflow -- the pending start with the official plans URL, the explicit
  operator confirmation plus probe-proven entitlement completion, the
  pending-without-re-redemption behavior, and the typed refusal and
  isolation boundaries.

### Modified Capabilities

- (none; canonical specs are synced later, not in this change)

## Impact

- Code: `app/modules/account_providers/antigravity_promo.py` (new; reuses
  `ProviderActivationRepository`, the probe seam and evidence types from
  `antigravity_activation`, and the existing `antigravity_promo` program);
  `app/modules/account_providers/api.py` (the two promo routes, the probe
  dependency seam and the principal-derived operator identity);
  `app/modules/account_providers/schemas.py` (the promo request and
  response models).
- Frontend: `frontend/src/features/provider-accounts/components/provider-account-promo-dialog.tsx`
  (new), `frontend/src/features/provider-accounts/components/provider-accounts-section.tsx`
  (row action wiring), `frontend/src/features/provider-accounts/schemas.ts`
  (promo outcome types and schemas), `frontend/src/features/provider-accounts/api.ts`
  and `frontend/src/features/provider-accounts/hooks/use-antigravity-actions.ts`
  (promo calls).
- Tests: `frontend/src/features/provider-accounts/components/provider-account-promo-dialog.test.tsx`
  (new dialog component coverage); `tests/unit/test_antigravity_promo.py`
  (new); `tests/integration/test_provider_accounts_promo_api.py` (new).
- OpenSpec: `openspec/changes/add-antigravity-promo-activation/` (new).
- No settings, no schema migration (the activation store already persists
  the program), no routing changes, no onboarding service change, no proxy
  change, no browser automation, and no checkout/payment material stored
  anywhere.
