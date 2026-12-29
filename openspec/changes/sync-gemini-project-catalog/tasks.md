# Tasks

## 1. Grant evidence

- [x] 1.1 Reproduce an empty new inventory and stale model eligibility after a same-time replacement with isolated SQLite.
- [x] 1.2 Invalidate the Gemini inventory on reimport and rotation; verify a changed grant cannot reuse proof.
- [x] 1.3 Retire replaced Gemini grant evidence on restore and test compensation with equal timestamps.
- [x] 1.4 Verify exact settings timestamps across the same compensation path when applied and original timestamps match.

## 2. Catalog discovery

- [x] 2.1 Fetch authorized, bounded, paginated model metadata and verify filtering and failure handling on loopback.
- [x] 2.2 Publish a complete snapshot atomically. Check empty, concurrent, revoked, failed and cancelled attempts.
- [x] 2.3 Exercise cold discovery through generation and confirm cross-project isolation.
- [x] 2.4 Sync the specs and context and validate the changes against canonical requirements.

## 3. Integration

- [x] 3.1 Run the relevant Gemini, pool, restore and release scope suites plus lint, type and strict specification checks.
