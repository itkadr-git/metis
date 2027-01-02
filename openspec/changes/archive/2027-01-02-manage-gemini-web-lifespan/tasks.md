# Tasks

## 1. Application lifetime

- [x] 1.1 Exercise opt-in and default application startup with an imported profile; reproduce the missing registry at the application boundary.
- [x] 1.2 Install a per-lifespan registry and non-overlapping sweep. Check withdrawal, restart, operation authorization and default route isolation.
- [x] 1.3 Close admission through retained references and account for pending handoffs. Test drain, cancellation, failure, late cleanup and the clean marker. Sync routing requirements and context.

## 2. Verification

- [x] 2.1 Validate the change and canonical specs; run lint and type checking.
- [x] 2.2 Verify the application lifespan, web sessions and related shutdown and release-scope tests from the built package.
