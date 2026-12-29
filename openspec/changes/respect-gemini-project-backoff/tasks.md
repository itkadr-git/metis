## 1. Backoff and dispatch

- [x] 1.1 Reproduce immediate readmission after an upstream refusal through the internal project entry point.
- [x] 1.2 Enforce scoped quota and rate backoff and bounded, independent transient recovery in the serving pool.
- [x] 1.3 Classify provider responses, defer health until the reservation is released and recheck the selected scope before generation.

## 2. Verification

- [x] 2.1 Verify project isolation, signed ownership, expiry, manual pauses, stale grants and settlement ordering with SQLite and loopback HTTP.
- [x] 2.2 Sync canonical requirements and check scoped regressions, lint, types and OpenSpec.
