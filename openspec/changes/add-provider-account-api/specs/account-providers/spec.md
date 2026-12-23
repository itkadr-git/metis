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
- **WHEN** provider accounts are onboarded, deleted, or state-transitioned
  through the HTTP surface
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

## ADDED Requirements

### Requirement: Operator lifecycle state transitions are explicit and graph-bounded

The provider account surface SHALL expose
`POST /api/provider-accounts/{provider}/{account_key}/state` behind the
dashboard session, dashboard admin access, and dashboard write access.
The request SHALL carry the target lifecycle state only and SHALL have no
credential field, and a completed move SHALL write the named record's
lifecycle state column only.

#### Scenario: An operator pauses and resumes one account

- **GIVEN** a stored `active` record and a principal with admin and write
  access
- **WHEN** the operator posts target `paused` and then target `active`
- **THEN** each answer reports the changed record together with its
  previous state, the record ends `active`, and its stored credentials,
  metadata, and timestamps are untouched

#### Scenario: A state request without admin or write access is refused

- **GIVEN** a stored record and a principal without dashboard admin or
  write access
- **WHEN** a state request is refused
- **THEN** the answer is the permission envelope (403), nothing is
  written, and no provider account audit event is recorded

### Requirement: State transition outcomes are idempotent or safely refused

A state transition request naming the record's current lifecycle state
SHALL succeed as an idempotent no-op that writes nothing. A move outside
the declared lifecycle transition graph SHALL answer the
`provider_state_transition_invalid` envelope (409) with nothing written,
a provider outside the registry SHALL answer `unknown_provider` (404),
and a record absent from the store SHALL answer
`provider_account_not_found` (404).

#### Scenario: A same-state request is an idempotent no-op

- **GIVEN** a stored record in `paused`
- **WHEN** the operator posts target `paused`
- **THEN** the answer reports no change with `paused` as the previous
  state and the rendered state, and nothing is written

#### Scenario: Reauth and terminal moves follow the declared graph

- **GIVEN** a stored record in `active`
- **WHEN** the operator posts `reauth_required`, then `active`, then
  `banned`
- **THEN** each declared move succeeds
- **WHEN** the operator posts any target other than `retired` for the
  `banned` record, or any target other than `retired` for a `retired`
  record
- **THEN** each request answers `provider_state_transition_invalid` (409)
  with the record unchanged, and `retired` accepts only its idempotent
  same-state request

#### Scenario: Missing and unknown identities answer safe envelopes

- **GIVEN** a state request naming a provider outside the registry, or a
  (provider, account key) pair with no stored record
- **WHEN** the request is answered
- **THEN** the answer is the `unknown_provider` (404) or
  `provider_account_not_found` (404) envelope with nothing written and no
  audit event

## MODIFIED Requirements

### Requirement: Provider account mutations write audit events

Each completed provider account mutation SHALL write one audit event --
`provider_account_onboarded` for an onboard/import,
`provider_account_deleted` for a deletion, and
`provider_account_state_changed` for a lifecycle state transition --
carrying the dashboard actor, a `provider_account` target of the provider
key and account key, and identity/lifecycle details only. A request
refused before a mutation SHALL write no provider account audit event.

#### Scenario: Onboarding, deletion, and state transitions are audited

- **GIVEN** a dashboard principal with admin and write access
- **WHEN** an account is onboarded, state-transitioned, and then deleted,
  and the deletion is repeated
- **THEN** one `provider_account_onboarded` event, one
  `provider_account_state_changed` event naming the previous and target
  states, and two `provider_account_deleted` events are recorded with the
  pair as target and the outcome as the detail

#### Scenario: Refused mutations leave no audit event

- **GIVEN** a principal without dashboard write access
- **WHEN** an onboard, delete, or state request is refused
- **THEN** no provider account audit event is written and the store is
  unchanged

### Requirement: Accounts UI exposes declared lifecycle actions

Provider account rows SHALL offer active→pause and paused/reauth→resume actions through the state route. Banned, retired and unknown states SHALL offer no recovery action. Controls SHALL require write access, show per-row busy state, refresh the list and surface safe errors.

#### Scenario: Pause and resume

- **WHEN** an operator pauses an active row and resumes it
- **THEN** the UI sends the declared target states and renders the refreshed lifecycle

#### Scenario: Read-only lifecycle controls

- **WHEN** the principal lacks write access or the row is banned/retired
- **THEN** no lifecycle mutation can be started from that row

## ADDED Requirements

### Requirement: Activation state is readable without credentials

`GET /api/provider-accounts/activations` SHALL return activation identity,
program, declared state and timestamps, with optional provider/account filters.
The route SHALL require dashboard admin access and SHALL NOT expose credentials
or provider response contents.

#### Scenario: Activation programs are listed independently

- **WHEN** an Antigravity account has activated account activation and pending promo
- **THEN** the route returns both records with their own states and no credential field

#### Scenario: Unknown provider is refused

- **WHEN** the filter names an unregistered provider
- **THEN** the route returns the safe unknown-provider error

### Requirement: Antigravity rows render independent activation states

Antigravity account rows SHALL group activation records by provider/account key and show account-activation and promo states independently of lifecycle. Other providers SHALL NOT show these badges. Loading or activation-query failure SHALL preserve the account list and show a separate non-secret indicator. Shared provider-account invalidation SHALL refresh activations after mutations.

#### Scenario: Independent badges on one row

- **WHEN** account activation is activated and promo is pending
- **THEN** the row shows both states next to, but distinct from, its lifecycle state

#### Scenario: Activation query failure preserves the list

- **WHEN** the activation request fails while accounts are available
- **THEN** rows stay visible and a separate safe warning appears