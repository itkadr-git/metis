## 1. Activation program

- [x] 1.1 Add `ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION` and declare
  it on the Antigravity provider descriptor only, keeping
  `ANTIGRAVITY_PROMO` declared and separate.

## 2. Eligibility verdict

- [x] 2.1 Add `AntigravityEligibilityVerdict` (confirmed, missing_project,
  ineligible, unknown) plus the allowlisted denial reason to the typed
  `loadCodeAssist` result.
- [x] 2.2 Compute the verdict from explicit evidence only: the
  `projectValidationError` marker, the `ineligibleTiers` block with the
  upstream denial-reason allowlist and ignore rules, well-formed
  paid/current/default tier ids, and the normalized quota project -- never
  the `free-tier` fallback.

## 3. Probe and service

- [x] 3.1 Add the probe options/evidence types and the default probe that
  runs `loadCodeAssist`, then `fetchAvailableModels` only on a confirmed
  verdict, then `retrieveUserQuotaSummary` only when demanded.
- [x] 3.2 Add `AntigravityAccountActivationService`: read-only account use,
  typed outcomes for missing account / unproven verdict / empty catalog /
  probe failure / graph refusal / already-activated, and the single
  `antigravity_account_activation` write through
  `ProviderActivationRepository`.

## 4. Tests

- [x] 4.1 Verdict coverage on fake HTTP responses: confirmed evidence,
  missing project, unknown (including the `free-tier` fallback trap),
  ineligible markers, `VALIDATION_REQUIRED`, snake_case variants, ignorable
  and uninterpretable rejection blocks.
- [x] 4.2 Probe coverage: catalog only on confirmed, quota only when
  demanded, probe failure propagation.
- [x] 4.3 Service coverage on the isolated store: activation writes only the
  account-activation program; missing/unknown/ineligible/empty-catalog never
  activate; promo, lifecycle and Gemini untouched; credential-safe results.

## 5. One-shot onboarding

- [x] 5.1 Carry the explicitly named eligibility tier on the
  `loadCodeAssist` result (`eligibility_tier_id`, paid -> current -> default
  allowed, never the `free-tier` fallback) and use it as the onboarding tier.
- [x] 5.2 Move `antigravity_account_activation` durably to `pending` before
  the `onboardUser` POST, fire the POST exactly once per record, and run the
  verify probe (`loadCodeAssist` with the provisioned project + catalog)
  before any activation.

## 6. Outcomes, reconciliation and single-flight

- [x] 6.1 Classify onboarding failures: ambiguous outcomes (timeout,
  transport, malformed payload, transient status, done-without-project) keep
  the record `pending`; definite refusals (rejected grant, ToS violation,
  HTTP 4xx, equivalent RPC statuses) return the typed `onboard_refused`
  failure and move the record to `failed` through the graph.
- [x] 6.2 Reconcile `pending` and `failed` records probe-first without any
  re-POST: proven evidence activates, unproven evidence leaves the record in
  its stored state.
- [x] 6.3 Gate all activation calls behind a process-local single-flight
  lock per (account, program), shared across service instances.

## 7. Metadata persistence

- [x] 7.1 Add
  `ProviderAccountRepository.set_provider_project_id_if_unchanged`: a
  conditional metadata write guarded on the credential ciphertext, touching
  only `provider_project_id` and refusing a fresher reimport.
- [x] 7.2 Stamp the proven project after the proof chain and report
  `reimport_superseded` (no activation, no overwrite) when the guard fails.

## 8. Tests

- [x] 8.1 Fake-upstream service coverage on isolated SQLite stores: full
  missing-project flow (pending -> onboard -> verify -> activated +
  metadata), concurrent calls firing exactly one POST, timeout
  reconciliation, repeat-pending without a POST, and credential-safe
  results and logs.
- [x] 8.2 Seam-level coverage: definite vs ambiguous refusal classification,
  unproven verify evidence, revoked records on the declared graph, stale
  reimport superseding the stamp, and access-expiry preservation.
- [x] 8.3 Repository coverage for the guarded metadata write: matching
  generation stamps, a fresher reimport refuses, a missing row refuses.

## 9. Operator activation API

- [x] 9.1 Expose
  `POST /api/provider-accounts/antigravity/activation/{account_key}` on the
  dashboard router: admin+write access, request-scoped repositories,
  injected probe/onboarding seams, typed outcome response (outcome, changed,
  allowlisted denial reason, catalog count), missing account 404, graph
  refusal 409, and one identity-plus-outcome audit event per completed
  request.
- [x] 9.2 Route-level integration tests on the real route, database and
  service: proven activation, idempotent repeat, missing account, typed
  ineligible/unknown/probe-failed refusals, pending reconciliation without a
  second POST, the one-shot onboarding flow, graph-refused 409, concurrent
  single-flight, admin/write denial, principal-identity audit, and
  credential/upstream leakage checks.
- [x] 9.3 Sync the operator API requirements into the canonical
  `antigravity-account-activation` spec.

## 10. Dashboard activation action

- [x] 10.1 Add the `Activate Antigravity` row action: Antigravity rows only,
  write-gated, busy per row, invoking
  `POST /api/provider-accounts/antigravity/activation/{account_key}` only on
  the operator click and refreshing the activation badges through the shared
  provider-account invalidation.
- [x] 10.2 Render typed outcomes truthfully: `activated`/`already_activated`
  as the only successes, every typed pending/refusal outcome as a warning
  naming the outcome, safe error envelopes as errors; no automatic
  activation, no popup, no success rewriting.
- [x] 10.3 Focused component tests: success, already-activated, typed
  pending/refusal outcomes, write denial, safe error envelope, badge
  invalidation (`provider-accounts-antigravity-activation.test.tsx`).
- [x] 10.4 Sync the dashboard-action requirements into the canonical
  `antigravity-account-activation` spec.
