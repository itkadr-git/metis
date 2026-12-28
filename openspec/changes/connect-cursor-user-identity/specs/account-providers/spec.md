## MODIFIED Requirements

### Requirement: The dashboard renders provider accounts on the accounts page

The accounts page SHALL show provider accounts with identity, lifecycle, timestamps and a provider filter. Dashboard admins MAY read it; add and delete SHALL require write access. Credential inputs SHALL be write-only and cleared after success and close. Cursor SHALL use its dedicated onboarding route. Deletion SHALL require confirmation. Only released providers SHALL expose onboarding controls.

#### Scenario: Stored facts and provider filter render

- **WHEN** an administrator opens the section and selects one provider
- **THEN** rows show identity, lifecycle and timestamps and only the selected provider remains

#### Scenario: Successful onboarding clears credentials

- **WHEN** an account is added successfully through the generic token form
- **THEN** the dialog closes and every token input is cleared without rendering a token value

#### Scenario: The Cursor path collects only the account key and the user API key

- **WHEN** a legacy client submits the explicit account key and a personal key
- **THEN** the dedicated route still accepts the two-field shape subject to owner verification, without access, refresh or ID tokens

#### Scenario: The Cursor path needs no manually assigned account key

- **GIVEN** an operator with write access using the Russian dashboard
- **WHEN** the provider toolbar and add dialog render
- **THEN** the shared add action is provider-neutral and the Cursor key import asks only for a masked personal API key, with no account key, access, refresh or ID token inputs

#### Scenario: The Cursor path submits to the Cursor onboarding route only

- **GIVEN** a completed Cursor add form
- **WHEN** the operator submits
- **THEN** only `apiKey` is sent to `POST /api/provider-accounts/cursor/onboard`, and the generic onboarding route is not called

#### Scenario: A failed Cursor onboarding keeps the form open without echoing the API key

- **WHEN** the Cursor onboarding route refuses with a safe error envelope
- **THEN** the dialog stays open, shows a safe message, keeps the masked API key for a corrected retry, and renders no API-key value as text

#### Scenario: Offline submission does not queue credentials

- **WHEN** the operator submits the Cursor form while the browser is offline
- **THEN** the request settles immediately as a failure instead of remaining queued for automatic replay
- **AND** the operator can close the dialog, clearing the form and mutation cache

#### Scenario: The Cursor success shows the safe usage summary and clears the API key

- **WHEN** a Cursor onboarding succeeds
- **THEN** the dialog renders the numeric-safe usage summary (billing-cycle bounds, included and remaining amounts, total percent, enabled flag) without upstream text, and closing it leaves no API-key value in the form
- **AND** usage proof alone does not claim that a model is available to a client

#### Scenario: The Copilot branch collects the account key without token inputs

- **GIVEN** a build with released GitHub Copilot support and a write-enabled operator who selects it
- **WHEN** the form renders
- **THEN** only the account key is offered and no access, refresh, or ID token input is rendered

#### Scenario: Deletion requires confirmation

- **WHEN** an operator chooses delete
- **THEN** a confirmation naming provider and account key precedes the request

#### Scenario: Read-only access disables mutations

- **WHEN** a principal lacks write access
- **THEN** add and delete controls are disabled

### Requirement: Cursor onboarding exchanges once and persists behind a usage proof

`POST /api/provider-accounts/cursor/onboard` SHALL require admin+write access. It SHALL verify the personal owner, exchange the same user API key once, fetch usage once as proof and persist the verified identity and encrypted access token only after all three succeed. It SHALL NOT store the API key or a refresh token.

#### Scenario: A successful onboarding lands one profile-optional record with its usage proof

- **GIVEN** a dashboard principal with admin and write access and a Cursor user API key with no previous owner record
- **WHEN** the route is called with `apiKey` alone
- **THEN** the owner is identified, the key is exchanged once, usage is fetched once with that grant and exactly one active record exists for the owner

#### Scenario: A failed exchange or proof answers safely and writes nothing

- **WHEN** owner lookup, API key exchange or usage proof fails
- **THEN** the envelope carries a fixed credential-safe message and code, the store is unchanged and no provider-account audit event is written

#### Scenario: A storage failure does not expose SQL parameters

- **GIVEN** successful upstream proof followed by a database failure containing encrypted credential parameters
- **WHEN** the route is answered
- **THEN** a fixed unavailable envelope is returned, the store is unchanged, no audit event is written and neither raw credentials nor ciphertext parameters appear in the response or logs

#### Scenario: Blank inputs are refused before any upstream call

- **GIVEN** a blank API key or an explicitly blank or null account key
- **WHEN** the request is answered
- **THEN** the generic `validation_error` envelope is returned, no upstream call runs, nothing is written and no provider-account audit event is recorded

## REMOVED Requirements

### Requirement: The Cursor account key stays operator-supplied

**Reason**: Manual labels cannot identify a personal grant, avoid duplicates or protect another user's access during rotation.

**Migration**: Omit `accountKey` on new dashboard requests. Existing clients can supply their prior alias subject to owner verification. Retain unverified historical records for deliberate reconciliation.

## ADDED Requirements

### Requirement: Cursor imports bind to one verified owner

The dedicated Cursor import SHALL resolve an account by provider-verified numeric user ID. It SHALL reuse a matching record or choose a stable local key. It MAY accept an explicit alias for a new owner. It SHALL reject ambiguous, mismatched and unverified replacements with a fixed conflict error. Raw token imports SHALL NOT create or overwrite verified bindings. Neither email nor any credential SHALL determine the stored key.

#### Scenario: A second key for one user keeps the same paused record

- **GIVEN** a previously verified Cursor user, possibly with an explicit alias, whose record is paused
- **WHEN** a fresh personal key for that user arrives without an account key
- **THEN** the same stored identity remains paused with new credentials and no duplicate is created

#### Scenario: A conflicting alias cannot replace another grant

- **WHEN** a supplied alias names a different or unverified owner, or a verified owner already uses a different alias
- **THEN** the request fails with a conflict, no credentials change, and the refusal produces no account audit event

#### Scenario: Generic import cannot forge or remove verified ownership

- **WHEN** a generic token import claims a reserved Cursor identity or targets an existing verified Cursor row
- **THEN** it fails before mutation even if it supplies matching identity metadata

#### Scenario: Concurrent enrollment retains at most one user binding

- **WHEN** two requests enroll the same verified Cursor owner under different aliases concurrently
- **THEN** at most one alias is stored for that owner
