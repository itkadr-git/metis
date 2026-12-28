# Tasks

## 1. Candidate packaging

- [x] 1.1 Align the package fields for 1.31.0-rc.1 and verify the tag and channel with the standard release checker and frozen lockfile.
- [x] 1.2 Require the explicit RC target and clean revision for local image builds; test stale and valid inputs with a recording Docker double, document the command and sync release-management.

## 2. Runtime and dashboard

- [x] 2.1 Switch version lookup to stable Metis releases, test cache and failures on the protected API and sync outbound-http-clients and settings documentation.
- [x] 2.2 Restrict the footer link to Metis, refresh test fixtures and verify the real API, header and compiled fallback in Chromium. Sync frontend-architecture.

## 3. Integrated checks

- [x] 3.1 Run server and frontend lint/typecheck, release and runtime regressions, local dashboard build and smoke, strict change and canonical validation.
