## Context

The activation store persists one `antigravity_promo` row per account, the
declared activation graph already carries `not_activated -> pending ->
activated` (plus the restart moves from `failed`/`revoked`), and the
account-activation change provides the probe seam
(`probe_antigravity_account`) that reads a stored account's decrypted
credentials and returns fail-closed eligibility evidence. The promo purchase
itself happens outside the product, by a human, in Google's official UI.

## Goals

- A promo activates only on two independent facts: an explicit operator
  confirmation of this promo on this account, and a probe-proven effective
  Antigravity entitlement.
- The workflow hands out exactly one external reference, the official
  Google One plans URL, and stores nothing about the purchase beyond the
  activation state.

## Non-Goals

- Browser automation, upstream redemption or payments endpoints, webhook
  consumption: the purchase is human-verified, never machine-claimed.
- Storing cookies, payment artifacts, campaign metadata or raw upstream
  payloads; the activation store has no column for them by design.
- Frontend work, onboarding service changes or proxy routing; lifecycle
  changes and any edit to `antigravity_activation.py` or the
  account-activation program.

## Decisions

### Two factors, both required

`complete` refuses before any probe unless a typed
`AntigravityPromoConfirmation` names `ANTIGRAVITY_PROMO`, exactly the
account being completed, and a non-empty operator -- so a confirmation
written for another program or account can never complete this one. The
probe then must return a confirmed verdict with a non-empty catalog.
Either factor alone refuses: without the confirmation the outcome is
`confirmation_refused`, without the entitlement `entitlement_pending` with
the record still `pending`.

### Start returns only the official URL

`start` writes `pending` (idempotent on a pending record) and returns the
constant official plans URL. No upstream call exists on this path, so
starting a redemption has no upstream side effect, and the URL can never
drift into a localized or query-signed variant.

### Entitlement pending never re-redeems

When the operator-confirmed membership stands but the entitlement has not
appeared (unconfirmed verdict or empty catalog), the record stays `pending`
and the outcome carries the probe facts but no new plans URL: the operator
re-completes later instead of buying twice. Probe failures behave the same
(`probe_failed`, record untouched); only the activated fast path skips the
probe entirely.

### One probe seam, one write path

The service reuses the account-activation module's probe types and defaults
its injected probe to `probe_antigravity_account`; tests substitute
evidence without HTTP. All writes go through
`ProviderActivationRepository.set_state`, so the declared activation graph
stays the only enforcer and a missing parent account is a typed refusal
before any write.

### Test isolation

Tests reuse the activation-repository harness against a throwaway file
database (`/tmp/metis-antigravity-promo.sqlite3`, removed by the fixture on
setup and teardown) with `PRAGMA foreign_keys=ON`, a fake probe seam, and
no network, live accounts or operator store.

### Operator API on the existing router

The promo surface lives on the existing `/api/provider-accounts` dashboard
router as `POST /antigravity/promo/{account_key:path}/start` and
`.../complete`, guarded like every other mutation by dashboard admin access
plus write access. The complete body carries an explicit `confirmed: true`
and an optional campaign reference; the typed confirmation is assembled
server-side, with the operator identity resolved from the authenticated
principal (username, then actor, then the fixed implicit-admin identity)
and the account from the URL path, so no client-supplied operator, account
or program value is trusted. The entitlement probe reaches the service
through a router dependency seam, so tests inject a recording probe without
touching the store.

Responses render the typed outcome, the changed fact, the official plans
URL, the echoed campaign reference, the allowlisted denial reason and the
catalog count only -- the service's project, tier and verdict facts stop at
the service boundary. A missing account maps onto the surface's safe
not-found envelope; every other typed outcome answers `200` with its
outcome named. Each request that produces a typed outcome writes exactly
one audit event whose actor comes from the principal and whose details
carry provider, program, outcome and changed facts only; access-denied
requests write none.

### Test isolation for the API surface

Integration tests drive the real routes over the shared test application
and its real database with the probe seam overridden, so the full FastAPI
dependency chain, audit pipeline and store writes run without network.

### The dialog mirrors the two-factor flow without extra state

The accounts table opens the promo dialog only through the row action: no
auto-popup, and the start POST fires only on the dialog's start click. The
dialog renders the official plans URL from the start response as an external
link exactly as issued and keeps it visible while the flow is pending. The
operator's confirmation is an explicit checkbox naming the current account;
the optional campaign reference is bounded to the backend's 256 characters
and never persisted client-side. Outcome rendering mirrors the API:
`activated`/`already_activated` close the dialog as the only successes,
`entitlement_pending` keeps the dialog pending and re-enabled for another
completion without a new start, and every other typed outcome or safe error
envelope renders as a non-success notice. Both answered steps invalidate the
shared provider-account query family so the promo badge refreshes.
