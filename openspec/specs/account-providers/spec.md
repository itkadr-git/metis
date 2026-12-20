## Purpose

Define immutable upstream account-provider descriptors and independent account lifecycle and activation state.

## Requirements

### Requirement: Upstream account providers are separately declared

The account-provider framework SHALL declare each upstream account family --
OpenAI Codex (ChatGPT), Gemini, Antigravity, Grok, Cursor, and GitHub Copilot
-- as its own provider descriptor with a unique provider key, a display name,
an identity family, a capability set, and a set of declared activation
programs. Descriptors SHALL be immutable code declarations, and no two
descriptors SHALL share a provider key.

#### Scenario: Roadmap providers are distinct descriptors

- **GIVEN** the default registry built from the declared descriptors
- **WHEN** its provider keys are listed
- **THEN** each of `openai_codex`, `gemini`, `antigravity`, `grok`, `cursor`,
  and `github_copilot` appears exactly once with its own descriptor

#### Scenario: Shared identity family does not merge providers

- **GIVEN** Gemini and Antigravity both declare the Google identity family
- **WHEN** the registry resolves descriptors by provider key
- **THEN** Gemini and Antigravity resolve to distinct descriptors with
  distinct provider keys, and the identity-family query returns exactly those
  two Google-family descriptors

### Requirement: Account state is scoped per provider and independent of identity family

Account lifecycle state SHALL be scoped to the pair of provider key and an
opaque provider-side account key. The identity family SHALL be descriptive
metadata only and SHALL NOT be used as an account state key. A lifecycle
change on one provider's account snapshot SHALL return a new snapshot and
SHALL NOT change any other provider's snapshot, including a snapshot of the
same underlying account on another provider.

#### Scenario: Antigravity ban leaves Gemini usable on the same Google account

- **GIVEN** a Gemini account snapshot and an Antigravity account snapshot that
  share one opaque Google account key, both active
- **WHEN** the Antigravity snapshot moves to `banned`
- **THEN** the Antigravity snapshot reports `banned` with an identity of
  (`antigravity`, account key)
- **AND** the Gemini snapshot still reports `active` with an identity of
  (`gemini`, account key)

#### Scenario: Transitions never mutate other snapshots

- **GIVEN** snapshots for two providers sharing an account key
- **WHEN** a lifecycle transition is applied to either snapshot
- **THEN** the starting snapshots keep their previous state and the result is
  a new snapshot for the same provider identity

### Requirement: Account lifecycle moves follow a declared graph

The account lifecycle SHALL support the states `active`, `paused`,
`reauth_required`, `banned`, and `retired`, moved only along a declared
transition graph in which `retired` is terminal. An undefined move SHALL raise
a state-transition error naming only the current and target state.

#### Scenario: Defined moves succeed and return new snapshots

- **GIVEN** an active account snapshot
- **WHEN** it is paused, resumed, marked reauth-required, recovered, banned,
  and retired in sequence
- **THEN** each step yields a snapshot in the requested state and the starting
  snapshot remains active

#### Scenario: Undefined moves are rejected safely

- **GIVEN** a banned account snapshot
- **WHEN** a caller attempts to move it directly to `active` or `paused`
- **THEN** the attempt raises a state-transition error carrying only the
  current and target state names

### Requirement: Activation programs are provider-scoped

A provider descriptor MAY declare activation programs, and only declared
programs SHALL be usable on that provider's accounts. Each declared program
SHALL carry its own activation state per account, moved only along a declared
transition graph over `not_activated`, `pending`, `activated`, `failed`, and
`revoked`. Using an undeclared program SHALL raise an error naming only the
provider key and program key.

#### Scenario: Antigravity promo never reaches Gemini

- **GIVEN** an Antigravity account and a Gemini account for the same Google
  account key; Antigravity declares `antigravity_promo`, Gemini declares no
  activation programs
- **WHEN** each account is asked for its `antigravity_promo` activation state
- **THEN** the Antigravity account answers, defaulting to `not_activated`
  before any activation record exists
- **AND** the Gemini account raises an unsupported-program error naming only
  `gemini` and `antigravity_promo`

#### Scenario: Activation moves follow their own graph

- **GIVEN** an Antigravity account with no promo record
- **WHEN** the promo moves through pending, activated, revoked, and back to
  pending
- **THEN** each step reports the requested activation state while undefined
  moves such as `not_activated` to `revoked` or `activated` to `pending` are
  rejected with the state-transition error

### Requirement: Activation state is independent of account lifecycle

Activation state SHALL be independent of account lifecycle state. Lifecycle
changes SHALL NOT read or write activation records, and activation changes
SHALL NOT change the lifecycle state. Revoking a program SHALL be an explicit
activation move.

#### Scenario: Promo activation survives lifecycle changes

- **GIVEN** an Antigravity account whose `antigravity_promo` is activated
- **WHEN** the account is paused and then banned
- **THEN** every resulting snapshot still reports `antigravity_promo` as
  `activated`, while the lifecycle states move to `paused` and then `banned`

#### Scenario: Activation changes leave lifecycle untouched

- **GIVEN** an active Antigravity account with no promo record
- **WHEN** the promo is moved to pending
- **THEN** the resulting snapshot reports the lifecycle state still `active`
  and the starting snapshot is unchanged


### Requirement: Provider account records are stored per provider identity

The provider account store SHALL persist one record per pair of provider key and opaque account key, and the pair SHALL be unique in the store. Upserting a record for an existing pair SHALL replace that record in place. A record for one provider SHALL be independent of any record another provider holds for the same account key. Deletion SHALL address exactly one pair and SHALL report whether a record was removed.

#### Scenario: Upserting an identity twice replaces one record

- **GIVEN** a stored record for (`antigravity`, account key)
- **WHEN** a snapshot for the same pair is upserted with different state, metadata, and credentials
- **THEN** the store holds exactly one record for the pair carrying the new state, metadata, and decrypted credentials

#### Scenario: Shared account key stays independent per provider

- **GIVEN** records for (`gemini`, account key) and (`antigravity`, account key)
- **WHEN** the Antigravity record moves to `banned` and is deleted
- **THEN** the Antigravity pair is gone and the Gemini record still reports `active` with its own credentials

#### Scenario: Explicit deletion reports absence

- **GIVEN** a stored record for (`gemini`, account key)
- **WHEN** the pair is deleted twice
- **THEN** the first deletion reports success and removes the record, and the second reports that nothing was removed

### Requirement: Provider account credentials are encrypted at rest

The store SHALL persist access, refresh, and id tokens only as `TokenEncryptor` ciphertext, and no column of the record SHALL carry plaintext credentials. The id token SHALL be optional; access and refresh tokens SHALL be required on write. Plaintext credentials SHALL leave the store only through an explicit decryption accessor.

#### Scenario: Stored ciphertext never contains plaintext

- **GIVEN** a record upserted with plaintext access, refresh, and id tokens
- **WHEN** the raw credential columns are read from the database
- **THEN** every credential column holds Fernet ciphertext and none of the plaintext token strings appear in storage

#### Scenario: Decryption returns the stored credentials

- **GIVEN** a stored record
- **WHEN** its credentials are decrypted through the repository accessor
- **THEN** the access, refresh, and id token values equal the values that were upserted, with an absent id token returned as absent

### Requirement: Stored lifecycle state maps onto the declared state machine

The store SHALL persist lifecycle state as declared `ProviderAccountState` values, and repository reads SHALL map the stored value onto the domain enum. A stored value outside the declared states SHALL raise a safe error naming only the provider key and the stored value, and a provider key outside the registry SHALL raise the unknown-provider error.

#### Scenario: Declared states round-trip through the domain

- **GIVEN** a snapshot in any declared lifecycle state
- **WHEN** it is upserted and mapped back to the domain
- **THEN** the mapped snapshot carries the same identity and lifecycle state

#### Scenario: Undeclared stored state fails closed

- **GIVEN** a stored record whose lifecycle state was changed outside the repository to an undeclared value
- **WHEN** the record is read through the repository
- **THEN** the read raises an error naming only the provider key and the stored value, never credentials

### Requirement: The provider account store stays out of routing

The provider account store SHALL NOT be read or written by request routing or account selection. Creating, replacing, or deleting store records SHALL NOT change routing or selection behavior, which remains owned by the existing account machinery until a provider integration change wires the store in.

#### Scenario: Store mutations leave routing untouched

- **GIVEN** the running proxy with its existing account pool
- **WHEN** provider account records are upserted, replaced, or deleted
- **THEN** no routing or selection code path consults the store, and the selection behavior is unchanged


### Requirement: Provider account onboarding lands store records through the declared lifecycle

The account-provider onboarding service SHALL accept a provider key, an opaque account key, optional identity metadata, and credential values, resolve the provider through the registry, and persist exactly one store record per (provider key, account key) identity through the provider account store. A first onboarding SHALL land the `active` lifecycle state. Onboarding SHALL stay out of request routing and account selection.

#### Scenario: First import lands an active record

- **GIVEN** a provider key in the registry and an account key with no stored record
- **WHEN** the account is onboarded with identity metadata and credentials
- **THEN** the store holds exactly one record for the pair in the `active` state, and the result maps back to the same identity and reports that a record was created with no previous state

### Requirement: Onboarding inputs are validated fail-fast with safe errors

An import with an empty account key, or an empty or whitespace-only required credential value, SHALL fail fast with an error naming only the provider key and the missing credential's role -- never a rejected value. A provider key outside the configured registry SHALL raise the unknown-provider error and write nothing.

#### Scenario: Invalid imports fail fast with safe errors

- **GIVEN** an import with an empty account key, or an empty or whitespace-only access, refresh, or id token value
- **WHEN** the payload is constructed
- **THEN** construction raises the identity or credential error naming only the provider key and the missing credential's role, and no rejected value appears in the message

#### Scenario: Unknown providers are rejected

- **GIVEN** a provider key outside the configured registry
- **WHEN** the account is onboarded
- **THEN** the attempt raises the unknown-provider error and nothing is written

### Requirement: Reimport is idempotent

Re-onboarding an existing (provider key, account key) identity SHALL update that identity's single record in place -- never create a second record -- and SHALL report that no record was created together with the lifecycle state the record had before the import.

#### Scenario: Reimporting an identity updates one record

- **GIVEN** a stored record for a provider identity onboarded earlier
- **WHEN** the same identity is onboarded again with rotated or identical credentials
- **THEN** the store still holds exactly one record for the pair, the result reports that no record was created with the previous state reported, and the decrypted credentials equal the latest import

### Requirement: Reimport lifecycle outcomes are deliberate

An `active` record SHALL stay `active` across a reimport; a `paused` record SHALL stay `paused` and SHALL NOT be silently resumed by token freshness; a `reauth_required` record SHALL move to `active` along the declared transition when fresh credentials arrive; a `banned` or `retired` record SHALL refuse the import with the declared state-transition error before any write and SHALL keep its previous state and credentials.

#### Scenario: Fresh credentials clear reauth-required

- **GIVEN** a stored record in `reauth_required`
- **WHEN** the identity is onboarded with fresh credentials
- **THEN** the record moves to `active` along the declared transition and the fresh credentials are stored

#### Scenario: Paused records are not silently resumed

- **GIVEN** a stored record in `paused`
- **WHEN** the identity is onboarded with fresh credentials
- **THEN** the record still reports `paused` with the fresh credentials stored in place

#### Scenario: Banned and retired records refuse reactivation

- **GIVEN** a stored record in `banned` or `retired`
- **WHEN** the identity is onboarded with fresh credentials
- **THEN** the attempt raises the declared state-transition error naming only the current and target states, and the stored record keeps its previous state and credentials

### Requirement: One identity subject maps to at most one account key per provider

When an import carries an identity subject, the service SHALL refuse it with a duplicate-identity error naming only the provider key and the conflicting account keys when a different account key on the same provider already carries that subject, leaving the existing record untouched. The same account key re-importing its own subject SHALL be accepted, an import without an identity subject SHALL never conflict, and the same subject under a different provider SHALL remain two independent records.

#### Scenario: Duplicate subject under a new account key is refused

- **GIVEN** a stored record for (`gemini`, account key A) carrying subject S
- **WHEN** (`gemini`, account key B) is onboarded carrying subject S
- **THEN** the import raises a duplicate-identity error naming `gemini` and the two account keys, and only account key A's record remains

#### Scenario: Subjects stay scoped per provider

- **GIVEN** a stored record for (`gemini`, account key A) carrying subject S
- **WHEN** (`antigravity`, account key B) is onboarded carrying subject S
- **THEN** both providers hold their own records for their own account keys

#### Scenario: Own-key reimports and subjectless imports never conflict

- **GIVEN** a stored record for (`gemini`, account key A) carrying subject S
- **WHEN** account key A is onboarded again carrying subject S, or other account keys on `gemini` are onboarded without a subject
- **THEN** each import updates or creates exactly its own record

### Requirement: Onboarding never persists or exposes plaintext credentials

The onboarding request payload SHALL carry credential values only in memory with the credential fields excluded from its `repr`; the onboarding result and every onboarding error SHALL carry identity and lifecycle information only; and persistence SHALL remain ciphertext-only through the provider account store.

#### Scenario: Plaintext credentials appear on no surface

- **GIVEN** an onboarding request carrying access, refresh, and id token values
- **WHEN** the payload and the result are rendered as strings, the raised onboarding errors are rendered as strings, and the raw credential columns are read from the store
- **THEN** no rendering and no stored column contains any plaintext token value, and the stored columns hold ciphertext that decrypts to the imported values
