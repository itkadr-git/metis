## 1. Backend recovery projection

- [x] 1.1 Reuse the auto-relogin planner to expose ready, pending, stopped and missing/incomplete counts without secrets.
- [x] 1.2 Count Grok lifecycle or latest-attempt reauthentication and extend the existing pool response compatibly.
- [x] 1.3 Add focused planner, repository and dashboard API regressions.

## 2. Pool summary and operator actions

- [x] 2.1 Render the recovery reasons and existing accounts/autologin links in the pool card.
- [x] 2.2 Localize all new strings and cover zero/missing credentials, Grok rejection and narrow rendering.

## 3. Verification

- [x] 3.1 Run backend dashboard/autologin tests and frontend pool/schema/i18n checks, lint, typecheck and build.
- [ ] 3.2 Validate the change and canonical capability strictly, verify production content and publish the revision.
