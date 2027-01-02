# Tasks

## 1. Observe grant loss during a turn

- [x] 1.1 Reproduce reuse of a withdrawn generation via the session registry after denied, failed and cancelled operations, including restoration during the failure notification.
- [x] 1.2 Recheck the grant after authorization and before slot release. Verify that stale generations fail on both paths, cleanup runs once, and a valid grant survives a denied operation.
- [x] 1.3 Sync the routing requirement and example, and verify that the canonical requirement matches the delta.

## 2. Verification

- [x] 2.1 Run lint, type checking and strict change and canonical OpenSpec validation.
- [x] 2.2 Verify the packaged registry with the Gemini Web integration tests, including the grant-loss scenarios.
