## 1. Reproduce

- [x] 1.1 Six public regressions failed before implementation. Twelve turns of one explicit session used all three accounts at the loopback HTTP relay. The other cases exposed spillover rebinding, raw client and anonymous cache keys, absent isolation with sticky threads disabled and reflected identity fields.

## 2. Implement

- [x] 2.1 Derive independent local and upstream identifiers; protect inputs and public output.
- [x] 2.2 Prefer eligible prior accounts within the existing dashboard policy and bound the table. Preserve a healthy route across brief saturation.

## 3. Verify

- [x] 3.1 The loopback HTTP relay served 240 turns across 20 explicit conversations on three accounts. All 220 continuations kept the original eligible account and isolated cache key across JSON and SSE, in ordered and shuffled runs.
- [x] 3.2 Verified distinct client keys, scopes, model remapping, anonymous calls, disabled affinity, failure, expiry, capacity, temporary spillover and return to the original account.
- [x] 3.3 Synced model-source-routing and context. Passed 22 focused tests and a 207-test regression run including one repeated echo case after its fixture typing fix. Strict change and canonical validation, 80/80 regular specs, make lint, ty and git diff --check passed. Provider-reported cache usage requires separate live measurement.
