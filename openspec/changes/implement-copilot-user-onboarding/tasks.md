# Tasks

## 1. OAuth client and flow

- [x] 1.1 Add public-route regressions for start, pending, success, cancellation, other-user denial, missing configuration, transport retry and terminal outcomes.
- [x] 1.2 Implement bounded GitHub OAuth calls, process-local flow ownership and dashboard configuration checks.
- [x] 1.3 Verify GitHub identity and organization before persistence; derive the account and refuse cross-owner takeover without secret or audit leaks.

## 2. Integration and verification

- [x] 2.1 Propagate dashboard ownership through provider onboarding and register the router without enabling model serving.
- [ ] 2.2 Run Copilot, provider and backup suites, lint, type checking and strict OpenSpec validation.
- [ ] 2.3 Exercise the packaged OAuth flow with synthetic loopback GitHub, publish the reviewed slice and clean artifacts. Live organization and SDK acceptance remain separate.
