## MODIFIED Requirements

### Requirement: Provider account credentials are encrypted at rest

The store SHALL persist access, refresh, and id tokens only as `TokenEncryptor` ciphertext and carry no plaintext credential in any column. The id token SHALL be optional and the access token SHALL be required on write. The refresh token SHALL follow the provider descriptor's declared credential profile: optional for the providers declaring the optional profile, required on write for the rest. Plaintext credentials SHALL leave the store only through an explicit decryption accessor.

#### Scenario: Stored ciphertext never contains plaintext

- **GIVEN** a record upserted with plaintext access, refresh, and id tokens
- **WHEN** the raw credential columns are read from the database
- **THEN** every credential column holds Fernet ciphertext and none of the plaintext token strings appear in storage

#### Scenario: Decryption returns the stored credentials

- **GIVEN** a stored record
- **WHEN** its credentials are decrypted through the repository accessor
- **THEN** the access, refresh, and id token values equal the values that were upserted, with an absent id token returned as absent and an absent refresh token returned as absent

#### Scenario: A profile-optional record stores a NULL refresh column

- **GIVEN** a provider whose descriptor declares the optional refresh-token credential profile
- **WHEN** a record is upserted without a refresh token
- **THEN** the store holds one record whose refresh column is NULL, the decrypted credentials report no refresh token, and the stored access token still decrypts to the imported value

### Requirement: Provider account onboarding lands store records through the declared lifecycle

The account-provider onboarding service SHALL accept a provider key, an opaque account key, optional identity metadata, an access token, an optional id token, and a refresh token gated by the provider descriptor's declared credential profile, resolve the provider through the registry, and persist exactly one store record per (provider key, account key) identity. A first onboarding SHALL land the `active` lifecycle state. Onboarding SHALL stay out of request routing and account selection.

#### Scenario: First import lands an active record

- **GIVEN** a provider key in the registry and an account key with no stored record
- **WHEN** the account is onboarded with identity metadata and credentials
- **THEN** the store holds exactly one record for the pair in the `active` state, and the result maps back to the same identity and reports that a record was created with no previous state

#### Scenario: A profile-optional provider onboards without a refresh token

- **GIVEN** a provider whose descriptor declares the optional refresh-token credential profile
- **WHEN** the account is onboarded with an access token and no refresh token
- **THEN** exactly one `active` record is stored with a NULL refresh column and no error is raised

### Requirement: Onboarding inputs are validated fail-fast with safe errors

An import with an empty account key, or an empty or whitespace-only required credential value, SHALL fail fast with an error naming only the provider key and the missing credential's role -- never a rejected value. The refresh token SHALL follow the provider descriptor's declared credential profile: required on profile-required providers, refused when present but blank on every provider. A provider key outside the registry SHALL raise the unknown-provider error and write nothing.

#### Scenario: Invalid imports fail fast with safe errors

- **GIVEN** an import with an empty account key, an empty or whitespace-only access or id token value, a missing or whitespace-only refresh token on a provider whose profile requires it, or a whitespace-only refresh token on a profile-optional provider
- **WHEN** the payload is constructed
- **THEN** construction raises the identity or credential error naming only the provider key and the missing credential's role, and no rejected value appears in the message

#### Scenario: Unknown providers are rejected

- **GIVEN** a provider key outside the configured registry
- **WHEN** the account is onboarded
- **THEN** the attempt raises the unknown-provider error and nothing is written

### Requirement: Onboarding over HTTP forwards one account to the onboarding service

The provider account surface SHALL expose
`POST /api/provider-accounts/onboard` behind the dashboard session,
dashboard admin and write access. The route SHALL forward the account's
identity, metadata, and credentials -- the refresh token exactly as
received, absent included -- to the onboarding service, and SHALL answer
the stored view with the created flag and the previous lifecycle state.
Response schemas SHALL NOT change; the descriptor's credential profile
decides the refresh requirement.

#### Scenario: A first onboard lands one active record over HTTP

- **GIVEN** a dashboard principal with admin and write access and a
  provider key in the registry
- **WHEN** one account is onboarded with identity metadata and credential
  values
- **THEN** the store holds exactly one record for the pair in the
  `active` state and the answer reports `created` with no previous state

#### Scenario: A profile-optional onboard over HTTP stores a NULL refresh

- **GIVEN** a provider whose descriptor declares the optional refresh-token
  credential profile
- **WHEN** one account is onboarded over HTTP without a refresh token
- **THEN** the store holds one record for the pair with a NULL refresh
  column and the answer reports the stored view unchanged in shape

#### Scenario: A reimport over HTTP reports the previous state and never creates a second record

- **GIVEN** a stored record onboarded earlier through the HTTP surface
- **WHEN** the same identity is onboarded again with rotated credentials
- **THEN** the store still holds exactly one record for the pair, the
  answer reports that no record was created together with the previous
  lifecycle state, and the stored credentials equal the latest import

## ADDED Requirements

### Requirement: Provider descriptors declare a refresh-token credential profile

Each provider descriptor SHALL carry an immutable `refresh_required` flag that declares whether the provider's upstream credential grant yields a refresh token. The flag SHALL default to required, and `cursor` and `github_copilot` SHALL declare the optional profile. The flag SHALL be declarative metadata only: it SHALL gate credential validation and storage, and SHALL NOT perform upstream calls, alter lifecycle state, or change any response schema.

#### Scenario: Roadmap providers carry the optional profile

- **GIVEN** the default registry built from the declared descriptors
- **WHEN** each provider's descriptor is read
- **THEN** `cursor` and `github_copilot` report the optional refresh-token profile, every other declared provider reports the required profile, and no two descriptors disagree with their declaration in code

#### Scenario: The profile gates onboarding only

- **GIVEN** a profile-optional provider with no stored record
- **WHEN** an import omits the refresh token
- **THEN** the import is accepted on the descriptor's flag alone, no upstream call is performed, and the lifecycle outcome follows the declared graph unchanged
