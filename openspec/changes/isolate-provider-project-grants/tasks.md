# Tasks

## 1. Reproduce

- [x] 1.1 Demonstrate a lease and a model crossing a project change on a temporary database.
- [x] 1.2 Cover project scopes, repeated stamps, stale writes and per-identity isolation with regression tests.

## 2. Implement

- [x] 2.1 Enforce project scope on account grants, owner pins, selection and conditional writes.
- [x] 2.2 Invalidate the affected catalog proof on changes, including imports and restore, and test restore compensation.
- [x] 2.3 Sync the capability requirements, context and operator guidance.

## 3. Verify

- [x] 3.1 Run isolated catalog, serving, restore and release-boundary checks, lint, types and OpenSpec validation. All 15 focused and 411 additional regression cases passed.
