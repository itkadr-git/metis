## MODIFIED Requirements

### Requirement: Cursor onboarding exchanges once and persists behind a usage proof

`POST /api/provider-accounts/cursor/onboard` SHALL require admin+write access. It SHALL exchange the Cursor user API key once, fetch usage once as proof and persist only after both succeed. The stored record SHALL use the operator's account key and carry no identity subject. It SHALL persist the exchanged access token and SHALL encrypt the original user API key as the durable refresh credential for a later exchange, even though the exchange response itself mints no refresh token. Historical records without that credential SHALL remain readable, but SHALL require fresh API-key onboarding before another exchange.

#### Scenario: A successful onboarding lands one profile-optional record with its usage proof

- **GIVEN** a dashboard principal with admin and write access, a Cursor user API key, and an account key with no stored record
- **WHEN** the route is called
- **THEN** the API key is exchanged exactly once, the usage endpoint is fetched exactly once with the exchanged access token, and exactly one `active` store record exists for the pair with no identity subject
- **AND** the exchanged access token and the original user API key are persisted encrypted for their respective current and future exchanges

#### Scenario: A failed exchange or proof answers safely and writes nothing

- **GIVEN** an API key exchange or a usage fetch that fails
- **WHEN** the route is answered
- **THEN** the envelope carries the client's fixed credential-safe message
- **AND** no provider account or audit row is written

#### Scenario: Blank inputs are refused before any upstream call

- **GIVEN** an onboarding request with a blank API key or a blank account key
- **WHEN** the request is answered
- **THEN** the generic `validation_error` envelope is returned, no upstream call runs, nothing is written, and no provider-account audit event is recorded

#### Scenario: Historical records lack the durable exchange credential

- **GIVEN** a stored Cursor record created before the user API key was preserved
- **WHEN** it is read or considered for another exchange
- **THEN** existing metadata remains readable, no credential is fabricated, and fresh API-key onboarding is required to renew it
