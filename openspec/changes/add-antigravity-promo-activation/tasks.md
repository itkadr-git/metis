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
