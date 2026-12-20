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

- Promo redemption, lifecycle, OAuth, request routing, serving and dashboard
  or API surfaces: the promo workflow is the parallel
  `add-antigravity-promo-activation` change.
- Cross-process coordination for onboarding: single-flight is process-local;
  a second replica could still race one, which the guarded metadata write and
  the declared graph absorb without double-activating.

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

### The onboarding is single-shot behind a durable pending (upstream-pinned)

`loadCodeAssist` with `mode=FULL_ELIGIBILITY_CHECK` answers `missing_project`
for an eligible account that was never onboarded; the documented repair is
exactly one `onboardUser` LRO. The record moves to `pending` BEFORE the POST,
so a crash, timeout or ambiguous outcome leaves a durable marker that makes
every later call reconcile with probes instead of re-POSTing -- upstream may
already be onboarding, and a second POST could double-provision. The
provisioned project is never trusted on its own: the verify probe re-runs
`loadCodeAssist` with that project as the requested project and the catalog
probe against it, and only `confirmed` evidence for that exact project with a
non-empty catalog activates.

### Definite refusal versus ambiguous outcome

A rejected grant, a Terms-of-Service violation, an HTTP 4xx answer or an
equivalent Google RPC status (`PERMISSION_DENIED`, `INVALID_ARGUMENT`,
`FAILED_PRECONDITION`, `UNAUTHENTICATED`, `NOT_FOUND`) means upstream saw and
refused this exact request: the typed `onboard_refused` failure moves the
record to `failed` through the declared graph, and later calls stay failed
without another POST. Everything else -- transport failures, the exhausted
deadline, a done LRO without a project, malformed or truncated payloads and
transient statuses -- is ambiguous: the record stays `pending`, and the next
call reconciles probe-first (proven evidence activates it, unproven evidence
leaves it). Only a fresh `not_activated` record starts an onboarding.

### Process-local single-flight

One `asyncio.Lock` per (provider, account, program) in a module-level
registry covers all service instances in the process: the second caller waits
and then reads the settled durable state (`already_activated` or the
reconciled state) instead of racing the POST. Locks bind to the running loop
on first use and are filled without an await between lookup and insert, which
is race-free under asyncio.

### One guarded metadata write

The proven project is stamped through
`ProviderAccountRepository.set_provider_project_id_if_unchanged`: a single
conditional UPDATE on the credential ciphertext the probes ran against (the
same idiom as `mark_reauth_required_if_unchanged`, with RETURNING). Fernet
ciphertext is per-write, so ANY reimport -- even re-encrypting identical
tokens -- moves the generation and the guard refuses: the reimported project
and `access_expires_at` win, nothing activates on stale evidence. Only the
project column is written; the graph move to `activated` is pre-checked with
the pure transition function and happens after the stamp, so a revoked record
never even gets the metadata.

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

### Operator API surface is outcome-facts only (dashboard-shaped)

`POST /api/provider-accounts/antigravity/activation/{account_key}` mirrors
the promo routes: dashboard session, admin+write access, request-scoped
`ProviderAccountsContext`, and module-level probe/onboarding dependency
seams (`get_antigravity_activation_probe`,
`get_antigravity_activation_onboard`) that default to the real client
callables. The service result is narrowed before rendering: outcome,
changed, allowlisted denial reason and catalog count only -- project id,
tier, verdict, client error code and credentials never leave the service. A
missing account maps to the surface's safe 404 envelope without a write or
audit event; `activation_graph_refused` maps to the safe 409 envelope after
its audit event; every other typed refusal renders as itself with
`changed=false`, never rewritten into a success. Each completed request
writes exactly one audit event (`provider_account_activated`) whose details
carry the provider, program, outcome and changed facts only.

### The dashboard action is click-only and outcome-truthful

The accounts table renders one `Activate Antigravity` action per Antigravity
row, write-gated like the other row mutations and busy per row while its own
request is in flight. The action fires the operator API only on click:
rendering, filtering and refetching never activate anything and never open a
popup. Outcome rendering mirrors the API contract -- `activated` and
`already_activated` are the only successes, every typed pending or refusal
outcome surfaces as a warning naming the outcome, and safe error envelopes
render their safe message. Every answered request invalidates the shared
provider-account query family so the activation badges refresh together.

### Test isolation

Service tests reuse the activation-repository harness: per-test in-memory
SQLite with `PRAGMA foreign_keys=ON`, plus file-based SQLite databases under
`tmp_path` for the flows that need two engines to observe one durable store
(the concurrent one-POST proof). The upstream is a scripted fake
`lease_http_session`, the same idiom the client tests use, so the real
client, probe and onboarding code runs without any network. No test touches
the operator database or live accounts.
