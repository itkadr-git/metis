## 1. Reproduce

- [x] 1.1 Before the fix, 16 unavailable choices reached the relay and 4 exact-function controls passed. Another 15 cases failed: both HTTP series lost `none` on the first request, responses exposed disabled calls, restrictions retained an undeclared name, and schema diagnostics were missing.

## 2. Implement

- [x] 2.1 Preserve the prohibition and reject unsatisfiable choices before admission.
- [x] 2.2 Gate disabled calls on the way back to JSON and SSE callers.
- [x] 2.3 Compare effective declarations after successful settlement without changing cache identity.

## 3. Verify

- [x] 3.1 Passed 35 tool-policy tests and 8 additional checks for cancellation, late completion and invalid counters. Both loopback series retained `none` on all eight requests. Five schema turns shared one cache identity and reported first, unchanged, reordered, changed, unchanged. Token counts came from a simulated provider.
- [x] 3.2 Passed 387 unit and 129 adjacent integration tests. Synced model-source-routing and context. Strict change and canonical validation, 80/80 regular specs, make lint, ty and git diff --check passed.
