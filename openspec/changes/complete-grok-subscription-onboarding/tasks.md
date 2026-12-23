## 1. Regression coverage

- [x] 1.1 Reproduce an authorized device account without a source through the dashboard route.
- [x] 1.2 Cover worker and dashboard success, concurrency, retry, failure, manual policy, identity and access scope.

## 2. Implementation

- [x] 2.1 Read a bounded catalog through the existing egress policy; reject invalid inventories.
- [x] 2.2 Store per-account attempts and capabilities with migration and stale-write checks.
- [x] 2.3 Reconcile the managed source with observed models, preserving operator settings and assignment boundaries.
- [x] 2.4 Report separate authorization and setup outcomes; add protected sync for existing accounts.
- [x] 2.5 Surface partial setup and retry in the operator interface.

## 3. Verification

- [x] 3.1 Isolated tests, migration round trip, lint, type checks and strict OpenSpec validation for the change and both affected specs. The CI canonical check passes. The additional repository-wide strict sweep reports 631 pre-existing warnings across 59 unaffected specs, matching the base.
- [ ] 3.2 Verify the configured subscription channel, client permissions and live catalog on an isolated candidate before rollout.
- [ ] 3.3 Verify the full client path with owner acceptance, real billing attribution and rollback.
