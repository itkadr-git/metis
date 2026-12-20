## Context

The activation store (`ProviderActivationRepository`) is store-only: it
persists declared programs per account but performs no upstream call. The
Antigravity client (`app/core/clients/antigravity.py`) already pins the daily
Cloud Code probes from the published CLIProxyAPI sources. This change joins
the two with the narrowest possible seam and keeps every other axis frozen.

## Goals

- Activation happens only on upstream proof, never on inference or fallback.
- Exactly one program is written, through exactly one repository.
- Failures are typed, credential-free, and never write activation state.

## Non-Goals

- `onboardUser`: upstream provisioning is deliberately out of scope; a missing
  project is a refusal (`missing_project`), not a prompt to provision.
- Promo, lifecycle, OAuth, routing, UI and canonical-spec edits.

## Decisions

### Verdict derives from explicit evidence only (upstream-pinned)

`login_eligibility.go` validates `projectValidationError` and the
`ineligibleTiers` block before any tier resolution, resolves the login tier
from `paidTier` -> `currentTier` -> default `allowedTiers` without a fallback,
and treats a block that cannot be confidently ignored as a rejection. The
client verdict mirrors that order and strictness. The `free-tier` fallback in
`default_tier` stays for tier resolution but never feeds the verdict, so an
incomplete response is `unknown`, not eligible. `VALIDATION_REQUIRED` and the
other denial reasons are protocol identifiers on a fixed allowlist; upstream
free text is never echoed.

### One probe seam, one write path

`AntigravityAccountActivationService` takes the account repository (read-only
use: `get` + `decrypt_credentials`), the activation repository (write path)
and an injectable probe callable, so tests substitute evidence without HTTP
and the default probe composes the existing client functions. The catalog
probe runs only on a confirmed verdict (an unconfirmed account cannot
activate regardless of its catalog) and must be non-empty; the quota probe
runs only under `require_quota_probe`. The service never writes
`failed`: failure paths return typed outcomes, leaving the activation row for
an operator or a later lifecycle change.

### Failure and idempotency order

The already-activated fast path is checked on the store first (cheap,
store-only, skips upstream probes entirely). Probes run before any write; a
probe error maps to `probe_failed` without propagating client exception text
(the client's messages are already fixed and credential-free). The declared
activation graph remains the only enforcer of the final move; a record the
graph refuses (e.g. `revoked`) is reported as
`activation_graph_refused` and stays unchanged.

### Test isolation

Service tests reuse the activation-repository harness: per-test in-memory
SQLite with `PRAGMA foreign_keys=ON`, so the composite foreign key behaves as
on the migrated store. No test touches the operator database, the network or
live accounts.
