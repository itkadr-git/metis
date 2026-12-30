# Spec Delta

## MODIFIED Requirements

### Requirement: The Copilot session exchange proves access before persistence

On a durable GitHub token the flow SHALL verify the GitHub user and required organization before any store write. Failure of either proof SHALL turn the flow terminal with a fixed credential-safe message, leave the store unchanged and write no audit event. No legacy Copilot session token or provider free text is required or rendered.

#### Scenario: A failed proof writes nothing

- **GIVEN** a token poll succeeded and the GitHub user or organization proof fails
- **WHEN** the poll is answered and repeated
- **THEN** the flow is terminal `error`, the store holds no new row and no audit event exists

#### Scenario: A passed proof precedes the only store write

- **GIVEN** a token poll and both identity and organization proofs succeed
- **WHEN** the poll completes
- **THEN** each proof ran before the store write and exactly one owner-bound record results

### Requirement: The Copilot session token is never stored or rendered

The legacy Copilot session token value SHALL NOT be persisted, returned or logged. The durable GitHub user token SHALL be stored only as ciphertext and SHALL NOT be returned or logged. The device code and raw upstream payloads SHALL have no field on any response schema. Success answers SHALL carry only safe account facts.

#### Scenario: Success answers metadata only

- **GIVEN** a completed flow with a durable GitHub token
- **WHEN** the success answer, captured logs, stored ciphertext columns and audit rows are inspected
- **THEN** the answer carries only safe account facts and neither token nor device code appears on those surfaces

### Requirement: The onboarding surface serves no model requests

The Copilot onboarding surface SHALL expose only configuration, start, poll, status and cancel routes: no route on this surface SHALL serve, proxy or route a model request. Wiring Copilot accounts into request serving requires a separate decision on user-scoped SDK sessions and deployment conditions.

#### Scenario: The surface is onboarding-only

- **GIVEN** the registered Copilot onboarding routes
- **WHEN** the application's route inventory is inspected
- **THEN** the surface contains exactly the configuration, start, poll, status and cancel routes and no request-serving path

## ADDED Requirements

### Requirement: Copilot start binds verified dashboard and GitHub ownership

The start request SHALL NOT accept an account key or provider subject. The flow SHALL bind the authenticated dashboard user's ID and the configured required organization. Completion SHALL derive a stable `copilot-user-<32 hex>` account key from the verified numeric GitHub user ID and persist that ID as `identity_subject`, the organization as `provider_project_id`, and the dashboard user as `owner_user_id`.

#### Scenario: A dashboard user completes onboarding

- **GIVEN** a configured OAuth client and a dashboard user with admin and write access
- **WHEN** the user's device flow completes with a verified GitHub user in the required organization
- **THEN** the stored account key is derived from the verified GitHub ID and the row carries that subject, organization and dashboard owner

#### Scenario: A client-supplied identity is not accepted

- **WHEN** a start request contains `accountKey`, `identitySubject`, `ownerUserId` or an organization
- **THEN** the route returns a validation error before any upstream call

### Requirement: Copilot success persists the durable GitHub token under verified ownership

A completed flow SHALL persist the encrypted GitHub user token with no refresh token under the verified account identity and dashboard owner. Reauthentication by the same owner SHALL preserve the existing lifecycle and account key. A verified GitHub subject already owned by another dashboard user SHALL refuse with `copilot_account_owned` and MUST NOT replace credentials or ownership.

#### Scenario: Same owner reauthenticates

- **GIVEN** an existing owner-bound account for the verified GitHub user
- **WHEN** the same dashboard user completes a fresh device flow for that user
- **THEN** one record remains and its previous lifecycle state is preserved

#### Scenario: Another dashboard user cannot claim the subject

- **GIVEN** the verified GitHub subject is already owned by another dashboard user
- **WHEN** a different dashboard user completes a flow for that subject
- **THEN** the response is a conflict and the stored credentials, lifecycle and owner remain unchanged

### Requirement: Copilot flow operations are bound to the initiating dashboard user

Start, poll, status and cancel SHALL require a dashboard user with admin and write access. An unknown flow or a flow initiated by another user SHALL produce the same safe not-found result. Cancellation SHALL clear the pending device code without upstream I/O and SHALL NOT create an account or audit event.

#### Scenario: Another user cannot poll or cancel

- **GIVEN** a pending flow initiated by user A
- **WHEN** user B polls, reads or cancels that flow
- **THEN** the result is safe not-found and the flow remains pending for A

#### Scenario: Owner cancels a pending flow

- **WHEN** user A cancels the pending flow
- **THEN** its device code is cleared, status is terminal `denied`, no provider call runs and no account or audit event is created

### Requirement: Copilot OAuth configuration is deployment-specific and optional

The application SHALL require `dashboard_settings.copilot_oauth_client_id` and `dashboard_settings.copilot_required_organization` only when onboarding starts. Missing configuration SHALL refuse start before provider I/O without adding environment fields, affecting other providers or model routes.

#### Scenario: Unconfigured connector refuses start

- **WHEN** either required setting is absent
- **THEN** start returns a fixed unavailable error and no GitHub call or flow write occurs

#### Scenario: Configuration update invalidates pending flows

- **WHEN** a security-authorized administrator replaces the OAuth client or required organization
- **THEN** pending flows are invalidated and the change is audited without client, organization or credential values
- **AND** existing owner-bound accounts are not rewritten

## REMOVED Requirements

### Requirement: The start account key is operator-supplied

The start request SHALL carry the stable opaque account key the account is stored under, and no request or response field on this surface SHALL name an identity subject. A blank account key SHALL answer the generic `validation_error` envelope before any upstream call, and the stored account key SHALL equal the operator-supplied value exactly.

#### Scenario: A blank account key is refused before any upstream call

- **GIVEN** a start request whose account key is blank
- **WHEN** the request is answered
- **THEN** the generic `validation_error` envelope is returned, no GitHub call runs, and no flow state is created

#### Scenario: The stored identity is the operator-supplied key

- **GIVEN** a start request carrying an account key
- **WHEN** the flow completes
- **THEN** the stored record is keyed by the operator-supplied value exactly and no identity subject is recorded

### Requirement: Success persists only the durable GitHub token under the operator account key

A completed flow SHALL persist the durable GitHub user token as the access credential with no refresh token and no identity subject, keyed by exactly the account key the operator supplied at start. Repeating the same account key SHALL update the one stored record through the existing idempotent onboarding path. The account key SHALL NOT be derived from the device code, the token, or the session metadata.

#### Scenario: First success lands one profile-optional record

- **GIVEN** a pending flow whose poll returns the durable GitHub token and whose proof exchange succeeds
- **WHEN** the poll completes
- **THEN** the store holds exactly one `github_copilot` record keyed by the operator-supplied account key whose access credential decrypts to the durable token, with no refresh credential and no identity subject

#### Scenario: Reimporting the same account key updates one record

- **GIVEN** a stored record onboarded earlier under an account key
- **WHEN** a fresh device flow completes for the same account key
- **THEN** the store still holds exactly one record for the pair, and the answer reports that no record was created together with the previous lifecycle state
