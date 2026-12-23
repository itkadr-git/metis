## 1. Reproduce

- [x] 1.1 Both loopback series sent A → B → A instead of A → A → B with affinity off. Seven selected owner regressions and 56 unsupported-reference checks failed before implementation; all four plain function controls passed.

## 2. Implement

- [x] 2.1 Block unsupported hosted references and unverified state before admission.
- [x] 2.2 Enforce owner generation, independent of soft affinity and cache identity.
- [x] 2.3 Publish scoped, bounded state associations only after successful settlement.

## 3. Verify

- [x] 3.1 Both JSON-first and SSE-first loopback sequences used A → A → B. Verified isolation, occupancy, grant replacement, model loss, expiry during egress, cooldown recovery and manual pause. All 78 ownership and reference tests and 6 lifecycle tests passed.
- [x] 3.2 Passed 345 adjacent checks including tools, explicit and implicit history, dispatch, selection and WebSocket denial. Synced model-source-routing and context. Strict change and canonical validation, 80/80 regular specs, make lint, ty and git diff --check passed.
