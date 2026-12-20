## ADDED Requirements

### Requirement: The provider account store exposes a dashboard list surface

The provider account surface SHALL expose `GET /api/provider-accounts`
behind the dashboard session and dashboard admin access, listing stored
records ordered by identity. The list SHALL accept an optional `provider`
query filter, and a filter naming a provider outside the registry SHALL
answer the `unknown_provider` envelope and list nothing. The surface
SHALL stay out of request routing and account selection.

#### Scenario: The provider filter narrows the listing and unknown providers are refused

- **GIVEN** stored records for two providers sharing one account key
- **WHEN** the dashboard lists with a `provider` filter naming one of them
- **THEN** exactly that provider's records are returned
- **WHEN** the filter names a provider outside the registry
- **THEN** the answer is the `unknown_provider` envelope and no record is
  listed

#### Scenario: API mutations leave routing untouched

- **GIVEN** the running proxy with its existing account pool
- **WHEN** provider accounts are onboarded or deleted through the HTTP
  surface
- **THEN** no routing or selection code path consults the surface, and
  the selection behavior is unchanged

### Requirement: A rendered provider account record carries identity, metadata, lifecycle and timestamps only

Every record rendered by the provider account surface SHALL carry the
record's provider key, account key, optional identity metadata, lifecycle
state, and last-refresh, created, and updated timestamps, and SHALL carry
no credential field, plaintext token, or stored ciphertext.

#### Scenario: The list renders identity, metadata, lifecycle and timestamps only

- **GIVEN** stored records carrying optional email, display name, and
  identity subject metadata
- **WHEN** the dashboard lists provider accounts
- **THEN** each record reports its provider key, account key, metadata,
  lifecycle state, and timestamps
- **AND** no rendered record carries a credential field, a plaintext
  token, or stored ciphertext

### Requirement: Onboarding over HTTP forwards one account to the onboarding service

The provider account surface SHALL expose
`POST /api/provider-accounts/onboard` behind the dashboard session,
dashboard admin access, and dashboard write access. The route SHALL
forward one account's identity, optional metadata, and credential values
to the onboarding service, and SHALL answer the stored record's view
together with whether the call created the record and the lifecycle state
the record had before the import.

#### Scenario: A first onboard lands one active record over HTTP

- **GIVEN** a dashboard principal with admin and write access and a
  provider key in the registry
- **WHEN** one account is onboarded with identity metadata and credential
  values
- **THEN** the store holds exactly one record for the pair in the
  `active` state and the answer reports `created` with no previous state

#### Scenario: A reimport over HTTP reports the previous state and never creates a second record

- **GIVEN** a stored record onboarded earlier through the HTTP surface
- **WHEN** the same identity is onboarded again with rotated credentials
- **THEN** the store still holds exactly one record for the pair, the
  answer reports that no record was created together with the previous
  lifecycle state, and the stored credentials equal the latest import

### Requirement: Onboarding refusals over HTTP map to safe dashboard envelopes

An onboarding request the onboarding service refuses SHALL answer a safe
dashboard envelope with nothing written: an unknown provider answers
`unknown_provider` (404), a duplicate identity subject answers
`duplicate_provider_identity` (409), a refused lifecycle move answers
`provider_state_transition_invalid` (409), and an incomplete credential
answers `incomplete_provider_account_credentials` (400).

#### Scenario: Onboarding refusals answer safe dashboard envelopes

- **GIVEN** an onboarding request that an unknown provider, a duplicate
  identity subject, a refused lifecycle move, or an incomplete credential
  refuses
- **WHEN** the request is answered
- **THEN** the dashboard envelope carries only provider keys, account
  keys, and state names, and nothing is written for the refused case

### Requirement: Provider account deletion is explicit, idempotent, and provider-scoped

The provider account surface SHALL expose
`DELETE /api/provider-accounts/{provider}/{account_key}` behind the
dashboard session, dashboard admin access, and dashboard write access.
Deletion SHALL remove exactly the one (provider key, account key) pair
and SHALL answer `deleted` with the pair removed, or `absent` with no
removal, both with a success status so a repeated deletion stays
idempotent. A provider outside the registry SHALL answer the
`unknown_provider` envelope.

#### Scenario: Deleting a pair removes exactly that pair

- **GIVEN** records for two providers sharing one account key
- **WHEN** one provider's pair is deleted
- **THEN** that pair is gone and the other provider's record for the same
  account key is untouched and still `active`

#### Scenario: Repeating a deletion reports absence

- **GIVEN** a provider pair already deleted
- **WHEN** the same pair is deleted again
- **THEN** the answer reports `absent` with no removal and no error

### Requirement: The provider account API never carries credential material

No provider account API response schema SHALL have a credential field,
and no response, error envelope, validation failure, or audit detail SHALL
carry a plaintext credential value or stored ciphertext. Payload
validation failures SHALL answer the generic dashboard
`validation_error` envelope.

#### Scenario: Responses and errors carry no plaintext or ciphertext

- **GIVEN** an onboarded account with access, refresh, and id token
  values, and requests that succeed and that are refused
- **WHEN** every response body, captured application log line, stored
  credential column, and audit row is inspected
- **THEN** no plaintext token value appears on any of these surfaces and
  no ciphertext value appears in any response body or log line

#### Scenario: Validation failures answer the generic envelope

- **GIVEN** an onboarding request that fails payload validation, such as
  a blank account key or an overlong credential value
- **WHEN** the request is answered
- **THEN** the dashboard envelope reports `validation_error` with a
  message that does not echo any field value

### Requirement: Provider account mutations write audit events

Each completed provider account mutation SHALL write one audit event --
`provider_account_onboarded` for an onboard/import and
`provider_account_deleted` for a deletion -- carrying the dashboard
actor, a `provider_account` target of the provider key and account key,
and identity/lifecycle details only. A request refused before a mutation
SHALL write no provider account audit event.

#### Scenario: Onboarding and deletion are audited

- **GIVEN** a dashboard principal with admin and write access
- **WHEN** an account is onboarded and then deleted, and the deletion is
  repeated
- **THEN** one `provider_account_onboarded` event and two
  `provider_account_deleted` events are recorded with the pair as target
  and removal or absence as the outcome detail

#### Scenario: Refused mutations leave no audit event

- **GIVEN** a principal without dashboard write access
- **WHEN** an onboard or delete request is refused
- **THEN** no provider account audit event is written and the store is
  unchanged

### Requirement: The dashboard renders provider accounts on the accounts page

The accounts page SHALL show stored provider accounts with identity metadata,
lifecycle and timestamps, plus a provider filter. Principals with dashboard
admin access MAY read the section. Add and delete controls SHALL require write
access. The add form SHALL support declared token providers with write-only
token inputs, clear credentials after success and on close, and require explicit
delete confirmation. It SHALL NOT expose stored credentials or add OAuth,
routing or lifecycle controls.

#### Scenario: Stored facts and provider filter render

- **WHEN** an administrator opens the section and selects one provider
- **THEN** rows show identity, lifecycle and timestamps and only the selected provider remains

#### Scenario: Successful onboarding clears credentials

- **WHEN** an account is added successfully
- **THEN** the dialog closes and every token input is cleared without rendering a token value

#### Scenario: Deletion requires confirmation

- **WHEN** an operator chooses delete
- **THEN** a confirmation naming provider and account key precedes the request

#### Scenario: Read-only access disables mutations

- **WHEN** a principal lacks write access
- **THEN** add and delete controls are disabled
