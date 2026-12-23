## 1. Reproduce

- [x] 1.1 Six public regressions failed: two attempted decryption while occupied, one repeated the held identity, two opened a second relay during teardown and one served expired credentials.

## 2. Implement

- [x] 2.1 Enforce current model, account availability and claim ownership on selection.
- [x] 2.2 Connect both Grok formats and release the owning slot on all exit paths. The original six public regressions now pass, including the two held teardown scenarios.
- [x] 2.3 Reproduced 16 stale sends and a pending selection that reused a rejected grant after 401. Added a fresh eligibility read before relay open. Verified 45 focused tests, including store failures at selection and final read, cancellation, transient catalog failure, and local ownership or expiry changes during session cleanup.

## 3. Verify

- [x] 3.1 Checked six concurrent acquisitions against three accounts, cancellation at session exit, health, rotation and late closes. A direct close after the first event initially left the account busy; the regression now covers concurrent closes and the replacement lease.
- [x] 3.2 Passed 35 focused and 346 neighboring tests, plus a two-connection loopback HTTP check. The third request produced one local busy refusal; the retry used the freed account while its peer remained occupied. Synced model-source-routing and context. Strict change and model-source-routing, 80/80 regular specs, make lint, ty and git diff --check passed.
- [x] 3.3 After the grant check, passed 181 neighboring JSON, SSE, serving and WebSocket tests plus 80 catalog, device onboarding, routing and tool-history tests. The two-key 401 race reached the simulated provider exactly once. Checked strict change and canonical validation, 80/80 regular specs, make lint, ty and git diff --check.
