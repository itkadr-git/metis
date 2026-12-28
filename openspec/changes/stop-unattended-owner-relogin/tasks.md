# Tasks

## 1. Owner intervention

- [x] 1.1 Reproduce an owner timeout followed by an automatic retry, then verify preservation of the step, halt, failure count and explicit resume through the supervisor and scheduler tests.
- [x] 1.2 Verify the locked claim gate protects a previously parked queue entry and a corrected import still follows operator intent.
- [x] 1.3 Verify a lost browser at an email challenge and old failed or expired email waits stay under operator control, while failures after leaving the challenge keep their normal behavior.

## 2. Pool and console

- [x] 2.1 Derive the dashboard and console intersection using one-to-one mappings; verify API output for mixed statuses and separate console records.
- [x] 2.2 Show routing, live recovery and console categories separately; verify localized panel tests, build and a narrow and wide screen.
- [x] 2.3 Exercise the email-code group, targeting one account, provider-hosted manual verification, cancelled removal and an ambiguous identity in API and UI tests.
- [x] 2.4 Synchronize canonical requirements, context and operator guidance. Check lint, types, strict change and canonical validation.
- [x] 2.5 Verify direct sign-in and email recovery skip background credit lookups and that closing the console restores the selected account's lookup.
