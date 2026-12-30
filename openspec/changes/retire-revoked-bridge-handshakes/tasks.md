# Tasks

## 1. Public regression

- [x] 1.1 Reproduce an initial `502 token_revoked` handshake through `/v1/responses`, including a pre-existing refresh warning, replacement selection, exactly-once body dispatch and exclusion on a later independent request.
- [x] 1.2 Cover hard ownership, ordinary 401 recovery, transient pre-dispatch transport failover and reservation-before-health ordering.

## 2. Bridge failover

- [x] 2.1 Classify only structured connection-phase access-token rejections and integrate guarded quarantine with lease release and movable-account exclusion.
- [x] 2.2 Defer full health settlement through the existing API-key lifecycle and preserve single-owner cleanup.
- [x] 2.3 Sync the account-routing contract and validate the change and canonical specification.

## 3. Verification and delivery

- [x] 3.1 Run focused public and unit regressions, related bridge/WebSocket tests, lint and type checking.
- [ ] 3.2 Exercise the packaged candidate through a real isolated HTTP request, publish the reviewed patch and remove generated artifacts. Production deployment requires separate approval of the exact image and commit.
