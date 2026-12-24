# Tasks

- [x] Add bounded weekly/monthly billing discovery with normalized parsing and credential-safe failures.
- [x] Add per-account billing persistence, migration and current-grant/current-attempt write guards.
- [x] Merge successful billing domains without erasing prior observations after partial or complete failure.
- [x] Expose the stored snapshot through `sourceSetup` without changing preview's read-only behavior.
- [x] Cover plan changes, independent accounts, partial failure, late writes, secret redaction and migration round trip.
- [x] Run focused Grok tests and profile checks.
- [ ] Run strict OpenSpec validation when the CLI is available.
- [ ] Publish, deploy and verify the production migration and synchronized snapshot; live provider acceptance remains part of G16.
