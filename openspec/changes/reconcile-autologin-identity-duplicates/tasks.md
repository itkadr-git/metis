## 1. Regression coverage

- [x] 1.1 Reproduce the production-shaped active/reauth duplicate in scheduler planning and prove email-only ownership bypass remains forbidden.
- [x] 1.2 Prove ordinary account imports keep the existing repository path.
- [x] 1.3 Add an integration test proving browser onboarding consolidates an exact identity duplicate and rebinds the marker to the survivor.

## 2. Implementation

- [x] 2.1 Project upstream identity fields and allow only exact duplicate mappings in the auto-relogin planner.
- [x] 2.2 Add an explicit identity-aware account-service path and use it from internal browser onboarding.

## 3. Verification

- [x] 3.1 Run focused autologin and account tests, lint, formatting, and type checks.
- [x] 3.2 Validate this change and the canonical autologin capability strictly after synchronization.
- [x] 3.3 Rehearse the full scheduler-to-onboarding duplicate reconciliation on isolated state before publication and production rollout.
