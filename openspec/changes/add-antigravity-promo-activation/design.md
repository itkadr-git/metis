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
- HTTP API/dashboard surface, lifecycle changes, and any edit to
  `antigravity_activation.py` or the account-activation program.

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
