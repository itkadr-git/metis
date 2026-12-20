## ADDED Requirements

### Requirement: Provider account onboarding lands store records through the declared lifecycle

The account-provider onboarding service SHALL accept a provider key, an
opaque account key, optional identity metadata, and credential values,
resolve the provider through the registry, and persist exactly one store
record per (provider key, account key) identity through the provider
account store. A first onboarding SHALL land the `active` lifecycle state.
Onboarding SHALL stay out of request routing and account selection.

#### Scenario: First import lands an active record

- **GIVEN** a provider key in the registry and an account key with no
  stored record
- **WHEN** the account is onboarded with identity metadata and credentials
- **THEN** the store holds exactly one record for the pair in the `active`
  state, and the result maps back to the same identity and reports that a
  record was created with no previous state

### Requirement: Onboarding inputs are validated fail-fast with safe errors

An import with an empty account key, or an empty or whitespace-only
required credential value, SHALL fail fast with an error naming only the
provider key and the missing credential's role -- never a rejected value.
A provider key outside the configured registry SHALL raise the
unknown-provider error and write nothing.

#### Scenario: Invalid imports fail fast with safe errors

- **GIVEN** an import with an empty account key, or an empty or
  whitespace-only access, refresh, or id token value
- **WHEN** the payload is constructed
- **THEN** construction raises the identity or credential error naming only
  the provider key and the missing credential's role, and no rejected value
  appears in the message

#### Scenario: Unknown providers are rejected

- **GIVEN** a provider key outside the configured registry
- **WHEN** the account is onboarded
- **THEN** the attempt raises the unknown-provider error and nothing is
  written

### Requirement: Reimport is idempotent

Re-onboarding an existing (provider key, account key) identity SHALL update
that identity's single record in place -- never create a second record --
and SHALL report that no record was created together with the lifecycle
state the record had before the import.

#### Scenario: Reimporting an identity updates one record

- **GIVEN** a stored record for a provider identity onboarded earlier
- **WHEN** the same identity is onboarded again with rotated or identical
  credentials
- **THEN** the store still holds exactly one record for the pair, the
  result reports that no record was created with the previous state
  reported, and the decrypted credentials equal the latest import

### Requirement: Reimport lifecycle outcomes are deliberate

An `active` record SHALL stay `active` across a reimport; a `paused` record
SHALL stay `paused` and SHALL NOT be silently resumed by token freshness; a
`reauth_required` record SHALL move to `active` along the declared
transition when fresh credentials arrive; a `banned` or `retired` record
SHALL refuse the import with the declared state-transition error before any
write and SHALL keep its previous state and credentials.

#### Scenario: Fresh credentials clear reauth-required

- **GIVEN** a stored record in `reauth_required`
- **WHEN** the identity is onboarded with fresh credentials
- **THEN** the record moves to `active` along the declared transition and
  the fresh credentials are stored

#### Scenario: Paused records are not silently resumed

- **GIVEN** a stored record in `paused`
- **WHEN** the identity is onboarded with fresh credentials
- **THEN** the record still reports `paused` with the fresh credentials
  stored in place

#### Scenario: Banned and retired records refuse reactivation

- **GIVEN** a stored record in `banned` or `retired`
- **WHEN** the identity is onboarded with fresh credentials
- **THEN** the attempt raises the declared state-transition error naming
  only the current and target states, and the stored record keeps its
  previous state and credentials

### Requirement: One identity subject maps to at most one account key per provider

When an import carries an identity subject, the service SHALL refuse it
with a duplicate-identity error naming only the provider key and the
conflicting account keys when a different account key on the same provider
already carries that subject, leaving the existing record untouched. The
same account key re-importing its own subject SHALL be accepted, an import
without an identity subject SHALL never conflict, and the same subject
under a different provider SHALL remain two independent records.

#### Scenario: Duplicate subject under a new account key is refused

- **GIVEN** a stored record for (`gemini`, account key A) carrying subject S
- **WHEN** (`gemini`, account key B) is onboarded carrying subject S
- **THEN** the import raises a duplicate-identity error naming `gemini` and
  the two account keys, and only account key A's record remains

#### Scenario: Subjects stay scoped per provider

- **GIVEN** a stored record for (`gemini`, account key A) carrying subject S
- **WHEN** (`antigravity`, account key B) is onboarded carrying subject S
- **THEN** both providers hold their own records for their own account keys

#### Scenario: Own-key reimports and subjectless imports never conflict

- **GIVEN** a stored record for (`gemini`, account key A) carrying subject S
- **WHEN** account key A is onboarded again carrying subject S, or other
  account keys on `gemini` are onboarded without a subject
- **THEN** each import updates or creates exactly its own record

### Requirement: Onboarding never persists or exposes plaintext credentials

The onboarding request payload SHALL carry credential values only in memory
with the credential fields excluded from its `repr`; the onboarding result
and every onboarding error SHALL carry identity and lifecycle information
only; and persistence SHALL remain ciphertext-only through the provider
account store.

#### Scenario: Plaintext credentials appear on no surface

- **GIVEN** an onboarding request carrying access, refresh, and id token
  values
- **WHEN** the payload and the result are rendered as strings, the raised
  onboarding errors are rendered as strings, and the raw credential columns
  are read from the store
- **THEN** no rendering and no stored column contains any plaintext token
  value, and the stored columns hold ciphertext that decrypts to the
  imported values
