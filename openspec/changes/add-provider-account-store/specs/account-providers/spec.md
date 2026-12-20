## ADDED Requirements

### Requirement: Provider account records are stored per provider identity

The provider account store SHALL persist one record per pair of provider key
and opaque account key, and the pair SHALL be unique in the store. Upserting
a record for an existing pair SHALL replace that record in place. A record
for one provider SHALL be independent of any record another provider holds
for the same account key. Deletion SHALL address exactly one pair and SHALL
report whether a record was removed.

#### Scenario: Upserting an identity twice replaces one record

- **GIVEN** a stored record for (`antigravity`, account key)
- **WHEN** a snapshot for the same pair is upserted with different state,
  metadata, and credentials
- **THEN** the store holds exactly one record for the pair carrying the new
  state, metadata, and decrypted credentials

#### Scenario: Shared account key stays independent per provider

- **GIVEN** records for (`gemini`, account key) and (`antigravity`, account
  key)
- **WHEN** the Antigravity record moves to `banned` and is deleted
- **THEN** the Antigravity pair is gone and the Gemini record still reports
  `active` with its own credentials

#### Scenario: Explicit deletion reports absence

- **GIVEN** a stored record for (`gemini`, account key)
- **WHEN** the pair is deleted twice
- **THEN** the first deletion reports success and removes the record, and the
  second reports that nothing was removed

### Requirement: Provider account credentials are encrypted at rest

The store SHALL persist access, refresh, and id tokens only as
`TokenEncryptor` ciphertext, and no column of the record SHALL carry
plaintext credentials. The id token SHALL be optional; access and refresh
tokens SHALL be required on write. Plaintext credentials SHALL leave the
store only through an explicit decryption accessor.

#### Scenario: Stored ciphertext never contains plaintext

- **GIVEN** a record upserted with plaintext access, refresh, and id tokens
- **WHEN** the raw credential columns are read from the database
- **THEN** every credential column holds Fernet ciphertext and none of the
  plaintext token strings appear in storage

#### Scenario: Decryption returns the stored credentials

- **GIVEN** a stored record
- **WHEN** its credentials are decrypted through the repository accessor
- **THEN** the access, refresh, and id token values equal the values that
  were upserted, with an absent id token returned as absent

### Requirement: Stored lifecycle state maps onto the declared state machine

The store SHALL persist lifecycle state as declared `ProviderAccountState`
values, and repository reads SHALL map the stored value onto the domain enum.
A stored value outside the declared states SHALL raise a safe error naming
only the provider key and the stored value, and a provider key outside the
registry SHALL raise the unknown-provider error.

#### Scenario: Declared states round-trip through the domain

- **GIVEN** a snapshot in any declared lifecycle state
- **WHEN** it is upserted and mapped back to the domain
- **THEN** the mapped snapshot carries the same identity and lifecycle state

#### Scenario: Undeclared stored state fails closed

- **GIVEN** a stored record whose lifecycle state was changed outside the
  repository to an undeclared value
- **WHEN** the record is read through the repository
- **THEN** the read raises an error naming only the provider key and the
  stored value, never credentials

### Requirement: The provider account store stays out of routing

The provider account store SHALL NOT be read or written by request routing
or account selection. Creating, replacing, or deleting store records SHALL
NOT change routing or selection behavior, which remains owned by the
existing account machinery until a provider integration change wires the
store in.

#### Scenario: Store mutations leave routing untouched

- **GIVEN** the running proxy with its existing account pool
- **WHEN** provider account records are upserted, replaced, or deleted
- **THEN** no routing or selection code path consults the store, and the
  selection behavior is unchanged
