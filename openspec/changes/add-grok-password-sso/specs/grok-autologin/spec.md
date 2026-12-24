# grok-autologin delta

## ADDED Requirements

### Requirement: Direct password SSO onboarding uses a browser fallback

When YesCaptcha is configured, Grok autologin SHALL first attempt `email/password → SSO → Build OAuth` before starting Chromium and SHALL use the existing browser worker when the direct path is unavailable. Password and raw SSO values SHALL NOT be persisted or logged. Solver failures SHALL NOT be classified as incorrect credentials.

#### Scenario: Direct login succeeds

- **GIVEN** valid credentials and a successful solver response
- **WHEN** SSO conversion returns OAuth tokens
- **THEN** the tokens are persisted once through the existing encrypted onboarding and the attempt finishes without starting Chromium or requesting owner browser input

#### Scenario: Direct path is unavailable

- **GIVEN** a missing key or solver/transport failure
- **WHEN** the direct worker cannot proceed
- **THEN** the same owned attempt continues through the existing browser worker without incrementing failures

#### Scenario: Credentials are rejected

- **GIVEN** the password-login endpoint explicitly rejects the credentials
- **WHEN** the direct worker handles the response
- **THEN** it stops without a browser retry or a second credential submission

### Requirement: SSO conversion is bounded and ownership-safe

SSO conversion SHALL use only allowlisted xAI endpoints and the official device flow, honor cancellation and polling timeouts, and persist success only while the original attempt is still owned. No late success may overwrite state after cancellation or replacement.

#### Scenario: Attempt is cancelled during direct login

- **GIVEN** a direct password login in progress
- **WHEN** the attempt is cancelled or replaced
- **THEN** network work stops and no onboarding marker or success state is written

#### Scenario: Solver exceeds its deadline

- **GIVEN** a solver that remains pending beyond the configured deadline
- **WHEN** the direct worker reaches the deadline
- **THEN** it stops polling and falls back to the browser without exposing the key or SSO material
