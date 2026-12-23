## 1. Workflow service

- [x] 1.1 Add `app/modules/account_providers/antigravity_promo.py`: the
  `AntigravityPromoActivationService` over `antigravity_promo`, the typed
  `AntigravityPromoConfirmation`, outcomes and results, and the official
  `GOOGLE_ONE_PLANS_URL` constant -- with `antigravity_activation.py`
  untouched.
- [x] 1.2 `start`: move the promo record to `pending` through
  `ProviderActivationRepository` (idempotent on pending, already-activated
  and missing-account fast refusals) and return only the official plans
  URL; no probe, no other axis.
- [x] 1.3 `complete`: validate the typed confirmation fail-closed (this
  program, this account, a named operator, a bounded optional campaign
  reference), then require a pending record, then prove the effective
  entitlement through the injected probe seam (`probe_antigravity_account`
  by default); only both facts write `activated`.
- [x] 1.4 Keep membership-without-entitlement pending without
  re-redemption: `entitlement_pending` carries the probe facts, no new
  plans URL and no `failed` write.

## 2. Tests

- [x] 2.1 Isolated-store coverage on
  `/tmp/metis-antigravity-promo.sqlite3` (removed by the fixture) with a
  fake probe: start pending and official-URL-only, both-factors success,
  missing/mismatched confirmations (no confirmation, another account,
  another program, unnamed operator, overlong campaign), entitlement
  pending (unconfirmed verdicts, empty catalog, later completion without a
  new start), repeat idempotence, probe failure, and the revoked restart
  path.
- [x] 2.2 Isolation and safety coverage: the account-activation program,
  the lifecycle axis, stored credentials and Gemini stay untouched;
  results and refusals carry no credential material; the campaign
  reference is echoed but never stored.

## 3. Operator API on the account_providers router

- [x] 3.1 Add the promo request/response schemas
  (`ProviderAccountPromoCompleteRequest`, `ProviderAccountPromoResponse`) to
  `app/modules/account_providers/schemas.py`: an explicit `confirmed` plus an
  optional bounded campaign reference on the request, and outcome, changed,
  plans URL, echoed campaign reference, denial reason and catalog count on
  the response -- no project id, tier, verdict, credential, raw upstream or
  payment field.
- [x] 3.2 Add `POST /antigravity/promo/{account_key:path}/start` and
  `.../complete` to `app/modules/account_providers/api.py` behind dashboard
  admin plus write access, running the real `AntigravityPromoActivationService`
  through the request-scoped repositories with the probe supplied by a
  router dependency seam; derive the operator identity from the
  `DashboardPrincipal` (username, then actor, then the fixed implicit-admin
  identity) and the account from the URL path; map a missing account onto
  the safe not-found envelope.
- [x] 3.3 Audit exactly one event per request that produces a typed outcome,
  with the actor from the principal and identity-plus-outcome details only;
  denied requests write no audit event.

## 4. Route-level integration tests

- [x] 4.1 Drive the real promo routes over the real test database with an
  injected recording probe (`tests/integration/test_provider_accounts_promo_api.py`):
  start pending with the official-URL-only body, both-factors completion,
  missing explicit confirmation without a probe, entitlement pending across
  verdicts with a later completion, idempotent start/complete repeats,
  admin and write denial, and the absent-account not-found envelope.
- [x] 4.2 Assert the audit and leakage contracts: exactly one
  identity-plus-outcome audit event per request, no campaign reference in
  audit details, and no token, ciphertext, project-id or payment material in
  responses, captured logs or audit rows.

## 5. Dashboard promo dialog

- [x] 5.1 Add the `Activate promo tariff` row action and dialog: open only
  on the operator action, write-gated, start on the explicit start click
  only, render the response's official plans URL as an external link, never
  store cookies or payment material.
- [x] 5.2 Confirm-and-complete step: explicit confirmation naming the
  current account, optional bounded campaign reference, typed outcome
  rendering with success only for `activated`/`already_activated`.
- [x] 5.3 Keep `entitlement_pending` pending in the dialog: the plans URL
  stays visible and completion can repeat without a new start; every other
  typed outcome and safe error envelope renders as a non-success notice.
- [x] 5.4 Focused component tests: user-action-only start, confirm+complete
  with the campaign reference, entitlement-pending retry, typed refusal,
  safe start failure, write denial, badge invalidation
  (`provider-account-promo-dialog.test.tsx`).
- [x] 5.5 Sync the dialog requirements into the canonical
  `antigravity-promo-activation` spec.
