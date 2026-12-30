# Tasks

## 1. Ownership boundary

- [x] 1.1 Add regressions for two users, legacy ownerless rows, owner deletion, backup compatibility and migration upgrade/downgrade.
- [x] 1.2 Add the linear owner migration, ORM mapping, preserve-by-default upsert and exact-owner repository lookup.
- [x] 1.3 Preserve the optional owner in backup and record the P01 user-scoped SDK execution boundary.

## 2. Verification and delivery

- [ ] 2.1 Run provider, backup and migration tests, lint, type checking and strict OpenSpec validation.
- [ ] 2.2 Build and verify the packaged migration, publish the reviewed slice and clean temporary artifacts. OAuth routes, SDK sessions and production deployment remain separate increments.
