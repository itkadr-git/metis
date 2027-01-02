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

### Requirement: Provider descriptors declare a refresh credential profile

Each provider descriptor SHALL carry an immutable `refresh_required` flag that declares whether the provider's upstream credential grant yields a refresh token. The flag SHALL default to required, and `cursor` and `github_copilot` SHALL declare the optional profile. The flag SHALL be declarative metadata only: it SHALL gate credential validation and storage, and SHALL NOT perform upstream calls, alter lifecycle state, or change any response schema.

#### Scenario: Roadmap providers carry the optional profile

- **GIVEN** the default registry built from the declared descriptors
- **WHEN** each provider's descriptor is read
- **THEN** `cursor` and `github_copilot` report the optional refresh-token profile, every other declared provider reports the required profile, and no descriptor disagrees with its declaration in code

#### Scenario: The profile gates onboarding only

- **GIVEN** a profile-optional provider with no stored record
- **WHEN** an import omits the refresh token
- **THEN** the import is accepted on the descriptor's flag alone, no upstream call is performed, and the lifecycle outcome follows the declared graph unchanged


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

### Requirement: Activation programs persist under the account identity

The store SHALL persist one activation record per triple of provider key,
opaque account key, and declared program, scoped to the stored account record
through a composite foreign key whose deletion cascades. An activation record
SHALL NOT read or write its parent account's lifecycle state, SHALL carry no
credential column, and persisting or moving one SHALL NOT make any upstream
call.

#### Scenario: Deleting the account removes its activation records

- **GIVEN** a stored Antigravity account whose `antigravity_promo` record is
  `activated`
- **WHEN** the account record is deleted
- **THEN** the activation records under that (provider key, account key)
  pair are removed by the cascade, and an activation move for the deleted
  pair is refused as a safe framework error naming only the keys

#### Scenario: Activation records carry no credential material

- **GIVEN** a stored activation record
- **WHEN** its columns are read from the database
- **THEN** every column is an identity or declared-state value, and no
  credential, token or secret column exists on the table

### Requirement: Stored activation state maps onto the declared graph

The store SHALL persist activation state as declared `ProviderActivationState`
values, mapped back onto the domain enum on every read. An unknown provider
key SHALL raise the unknown-provider error, a program the provider does not
declare SHALL be refused before any read or write, an undeclared move SHALL be
rejected before any write, a same-state request SHALL write nothing, and an
undeclared stored value SHALL fail closed with a safe error naming only the
keys and the stored value.

#### Scenario: Declared activation moves round-trip through the store

- **GIVEN** a stored Antigravity account
- **WHEN** the promo moves `pending` -> `activated` -> `revoked` ->
  `pending` through the repository
- **THEN** each read reports the applied declared state and exactly one row
  exists for the triple

#### Scenario: Same-state requests write nothing

- **GIVEN** a stored activation record in `activated`
- **WHEN** the same state is requested again
- **THEN** the row is unchanged and the outcome reports no change, and a
  `not_activated` -> `not_activated` request for an identity with no record
  creates no row

#### Scenario: Undeclared moves and undeclared programs are refused

- **GIVEN** a stored Antigravity account and a stored Gemini account behind
  the same Google account key
- **WHEN** an undeclared activation move such as `activated` -> `pending` is
  requested on Antigravity, or the `antigravity_promo` program is read or
  moved on Gemini
- **THEN** the repository raises the state-transition error or the
  unsupported-program error before any write, the stored rows are unchanged,
  and the errors name only provider, account, program and state keys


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

### Requirement: Provider account ownership can be bound to a dashboard user

A provider account MAY store a nullable `owner_user_id` for the dashboard user authorized to resume its operations. Existing rows remain ownerless and user deletion sets this field to NULL. Upsert SHALL preserve the owner by default. Owner-scoped lookup MUST match provider, account key and exact owner; other identity fields SHALL NOT establish ownership.

#### Scenario: Two dashboard users cannot inherit each other's account

- **GIVEN** user A owns a stored Copilot provider account and user B does not
- **WHEN** each user performs an owner-scoped lookup for that account
- **THEN** A receives the account and B receives no account
- **AND** matching the account key, email or GitHub subject alone does not change the result

#### Scenario: Existing rows and user deletion preserve credentials

- **GIVEN** a historical provider account without an owner and a new account owned by user A
- **WHEN** migrations run or user A is deleted
- **THEN** the historical row remains ownerless and the new row's owner becomes NULL
- **AND** credentials and the provider/account identity remain stored

### Requirement: Provider account owner metadata remains backup-compatible

Backup version 1 SHALL preserve the optional owner and accept historical documents without it, storing NULL for that field on restore.

#### Scenario: Legacy backup restores ownerless metadata

- **WHEN** a version 1 backup document omits `owner_user_id`
- **THEN** restore accepts the document and stores NULL for the owner
- **AND** a document containing the optional owner preserves it when the referenced user exists

#### Scenario: Backup restores without the referenced dashboard user

- **WHEN** a backup names an owner who is absent on the target installation
- **THEN** restore stores NULL for that owner instead of failing the foreign key
- **AND** the provider account and credentials are restored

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

### Requirement: The provider account store stays out of ChatGPT routing

The provider account store and the serving pool SHALL NOT be read or written
by ChatGPT request routing or account selection, with one activated exception:
the `grok_subscription` model-source serving path SHALL acquire and settle
leases through the pool under the Grok routing capability's health rules. No
other route, dashboard surface, or LoadBalancer path SHALL consult the pool;
activating it for another provider SHALL be a separate provider integration
change.

#### Scenario: Store mutations leave ChatGPT routing untouched

- **GIVEN** the running proxy with its existing account pool
- **WHEN** provider account records are upserted, replaced, or deleted
- **THEN** no ChatGPT routing or selection code path consults the store, and
  the selection behavior is unchanged

#### Scenario: The serving pool serves the Grok source path only

- **GIVEN** the running proxy with an enabled `grok_subscription` source
- **WHEN** requests are routed and accounts are selected
- **THEN** only the Grok model-source serving path consults the serving pool,
  and the ChatGPT LoadBalancer behavior is unchanged



### Requirement: The serving pool selects only active accounts per provider

The serving pool SHALL select accounts of one provider at a time, keyed by
the pair of provider key and opaque account key, and SHALL consider only
store records whose lifecycle state is `active` and whose cooldown has
expired. When no record qualifies, the pool SHALL answer with an empty
result and no error, and a provider key outside the registry SHALL raise the
unknown-provider error.

#### Scenario: Non-active lifecycle states are never selected

- **GIVEN** one provider's records in `paused`, `reauth_required`, `banned`,
  and `retired`, plus one `active` record
- **WHEN** an account is selected
- **THEN** the active pair is served, and a later selection keeps serving
  that pair rather than any non-active record

#### Scenario: A provider with no selectable record answers empty

- **GIVEN** a provider with no records, or with every `active` record
  cooling down
- **WHEN** an account is selected
- **THEN** the answer is empty with no error raised

### Requirement: Serving selection is deterministic, fair, and replica-local

Rotation and health SHALL stay in replica memory, keyed by provider and account except for shared Gemini quota pauses keyed by project and native model. Selection SHALL follow least-recently-served order under the injected clock, with a per-selection ordinal and account-key fallback making it deterministic. The stored `last_refresh` timestamp SHALL NOT be used as a usage signal.

#### Scenario: Consecutive selections rotate fairly

- **GIVEN** three `active` records of one provider
- **WHEN** six accounts are selected in sequence
- **THEN** each record serves exactly twice and the cycle repeats in the
  same deterministic order

#### Scenario: A fresh pool repeats the same order

- **GIVEN** the same stored records
- **WHEN** a new pool instance selects accounts
- **THEN** the sequence matches the first pool's opening cycle

#### Scenario: A standing clock cannot collapse fairness

- **GIVEN** selections made without the injected clock advancing
- **WHEN** the next selection happens
- **THEN** the least-recently-served record by selection ordinal wins and no
  record repeats while an equally eligible record waits

### Requirement: Failure cooldowns are per-account, bounded, and expire

Except for shared Gemini model limits, failures SHALL cool only the reported provider account. The first delay SHALL use the weighted base, grow with consecutive failures under the backoff factor, and respect positive retry hints within the maximum. Expiry SHALL restore eligibility under the injected clock. A cooldown MUST NOT affect another provider's record for the same account key.

#### Scenario: A reported failure cools only its identity

- **GIVEN** records for two providers sharing one account key
- **WHEN** one provider's acquired account reports a rate-limit failure
- **THEN** that identity cools down and stops being selected, while the
  other provider's record for the same account key stays selectable with no
  remaining cooldown

#### Scenario: Backoff grows with consecutive failures and stays bounded

- **GIVEN** an account that keeps failing without an intervening success
- **WHEN** failures are reported and each cooldown expires
- **THEN** the applied delay grows by the backoff factor and never exceeds
  the maximum cooldown

#### Scenario: Cooldown expiry restores eligibility

- **GIVEN** an account cooling down for its applied delay
- **WHEN** the injected clock advances past the cooldown
- **THEN** the account is selected again

### Requirement: Gemini model quota pauses are shared within a project

For Gemini model leases the pool SHALL apply rate and quota backoff to the project and native model on this replica. A blocked scope MUST be ineligible across accounts. A transient failure SHALL use the affected account's existing backoff. Delays SHALL use the pool clock, weights, backoff and cap. Success MUST NOT cancel another in-flight request's active project pause. Expiry MUST preserve manual pauses and grant requirements.

#### Scenario: Another grant shares the quota

- **WHEN** a selected Gemini model receives a rate or quota failure
- **THEN** another account in the same project cannot acquire that model during the pause
- **AND** a different project, a different model and other providers retain independent eligibility

#### Scenario: Recovery and ownership

- **WHEN** the affected account reports a transient failure
- **THEN** a fresh eligible selection can use another free account in the same project but a required owner remains exclusive
- **AND** advancing the clock restores only otherwise eligible accounts

### Requirement: Success and release never penalize an account

Reporting success SHALL clear the account's cooldown and failure streak, so
the next failure starts from the base delay again. Releasing an acquired
lease SHALL record no health effect, and ending an upstream use through a
disconnect or idle timeout without an explicit failure report SHALL leave
the account's eligibility unchanged.

#### Scenario: Success clears health and resets backoff

- **GIVEN** an account cooled down by a reported failure
- **WHEN** success is reported
- **THEN** the account is immediately eligible again, and a following
  failure applies the base delay rather than a multiplied one

#### Scenario: Release and idle ends leave health untouched

- **GIVEN** an acquired lease for an account with no failure reported
- **WHEN** the lease is released, or its upstream use ends by disconnect or
  idle timeout
- **THEN** no cooldown applies and the stored lifecycle state is unchanged

### Requirement: Credentials decrypt only for the selected record

The pool SHALL decrypt the credentials of exactly the one record selected by
a call, and SHALL NOT decrypt losing candidates. The selected credentials
SHALL exist only inside the returned lease, the lease and its rendered
string SHALL carry identity only -- no plaintext credential and no stored
ciphertext -- and an undecryptable selected record SHALL fail the selection
with a safe error naming only the provider key and account key.

#### Scenario: Only the winner's credentials are decrypted

- **GIVEN** several `active` records of one provider
- **WHEN** one account is selected
- **THEN** exactly the selected pair is returned with credentials that
  decrypt to its stored values, and no other record is decrypted

#### Scenario: An undecryptable winner fails safely

- **GIVEN** the selected record whose stored ciphertext cannot be decrypted
- **WHEN** the selection is attempted
- **THEN** a safe error naming only the provider key and account key is
  raised, and neither plaintext tokens nor ciphertext appear in the message

#### Scenario: The lease renders identity only

- **GIVEN** an acquired lease carrying decrypted credentials
- **WHEN** the lease is rendered as a string
- **THEN** no plaintext credential value and no stored ciphertext appear in
  the rendering

### Requirement: Auth rejection moves active accounts to reauth-required only when unchanged

An upstream 401/403 verdict SHALL be recorded through a conditional repository transition moving a record from `active` to `reauth_required` only when the row still holds the credential ciphertext -- and, when guarded, the last-refresh -- the lease was acquired against. A fresher reimport or operator lifecycle change SHALL win: the transition SHALL write nothing and answer that it did not apply. It SHALL accept no plaintext and SHALL NOT re-encrypt credentials.

#### Scenario: An unchanged record moves to reauth-required

- **GIVEN** an acquired lease whose record is still `active` with the
  captured ciphertext and last-refresh
- **WHEN** the auth rejection is reported
- **THEN** the transition reports that it applied and the stored state is
  `reauth_required`

#### Scenario: A fresher reimport wins over a stale report

- **GIVEN** an acquired lease and a reimport that rotated the credentials
  before the report arrives
- **WHEN** the stale lease reports an auth rejection
- **THEN** the transition reports that it did not apply, the record stays
  `active`, and the stored credentials remain the freshly imported values

#### Scenario: An operator's lifecycle change wins over a stale report

- **GIVEN** an acquired lease and a record an operator moved to `paused` or
  `banned` with the same ciphertext
- **WHEN** the stale lease reports an auth rejection
- **THEN** the transition reports that it did not apply and the record keeps
  the operator's state

#### Scenario: A guard mismatch writes nothing

- **GIVEN** a conditional transition called with a wrong expected
  ciphertext, a wrong expected last-refresh, or an identity with no record
- **WHEN** the transition is attempted
- **THEN** it reports that it did not apply and the stored record keeps its
  previous state and credentials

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

- **GIVEN** an import with an empty account key, an empty or whitespace-only access or id token value, a missing or whitespace-only refresh token on a profile-required provider, or a whitespace-only refresh token on a profile-optional provider
- **WHEN** the import is constructed or onboarded
- **THEN** it raises the identity or credential error naming only the provider key and the missing credential's role, and no rejected value appears in the message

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

#### Scenario: Provider account audit targets fit the storage limit

- **GIVEN** a completed provider account mutation
- **WHEN** the audit target is recorded
- **THEN** the target is `provider:accountKey` if it fits 128 characters, otherwise `provider:sha256:<hex>` with the lowercase SHA-256 digest of the UTF-8 account key
- **AND** the details retain the full account key

#### Scenario: Refused mutations leave no audit event

- **GIVEN** a principal without dashboard write access
- **WHEN** an onboard, delete, or state request is refused
- **THEN** no provider account audit event is written and the store is
  unchanged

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

### Requirement: Accounts UI exposes declared lifecycle actions

Provider account rows SHALL offer active→pause and paused/reauth→resume actions through the state route. Banned, retired and unknown states SHALL offer no recovery action. Controls SHALL require write access, show per-row busy state, refresh the list and surface safe errors.

#### Scenario: Pause and resume

- **WHEN** an operator pauses an active row and resumes it
- **THEN** the UI sends the declared target states and renders the refreshed lifecycle

#### Scenario: Read-only lifecycle controls

- **WHEN** the principal lacks write access or the row is banned/retired
- **THEN** no lifecycle mutation can be started from that row

### Requirement: Accounts UI drives the Copilot device flow safely

The add form SHALL run the GitHub Copilot device flow under the operator's
account key. It SHALL start only on the explicit start action, follow server
poll intervals including `slow_down`, keep transport refusals pending, and
finish success with the account result and session metadata. Closing,
provider switch, or unmount SHALL cancel timers and drop late answers. Flow
ids, device codes, and token values SHALL NOT be rendered.

#### Scenario: Pending, slow down, and success render in one flow

- **WHEN** the provider answers pending, then `slow_down`, then success
- **THEN** the UI follows the updated intervals, shows the account result with the session expiry and refresh metadata, refreshes the account list, and never renders the flow id or a token

#### Scenario: A transport refusal keeps the flow retryable

- **GIVEN** a poll answered pending with the fixed safe transport message
- **WHEN** the operator waits
- **THEN** the flow stays pending with the safe note shown and keeps polling until it succeeds or turns terminal

#### Scenario: Terminal outcomes are safe and restartable

- **WHEN** the flow turns expired, denied, or error
- **THEN** the UI shows the fixed safe message, schedules no further polls, and can start a fresh flow under the same account key

#### Scenario: Closing, switching, or unmounting cancels the flow

- **GIVEN** a pending flow when the dialog closes, the provider changes, or the section unmounts
- **WHEN** a late poll answer arrives afterwards
- **THEN** no further poll is scheduled, the answer produces no toast or state update, and reopening offers the intro again

#### Scenario: The start action needs a non-blank account key

- **GIVEN** the Copilot branch with an empty account key
- **WHEN** the operator looks at the start action
- **THEN** the action stays disabled, and a refused start shows the safe envelope message without leaving flow state behind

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

### Requirement: Gemini pilot account rows report current project setup

The account list SHALL expose `geminiSetup` only to a currently authorized pilot administrator for an enrolled Gemini account matching the permitted subject and project. The read-only summary SHALL contain the display label, API billing mode, setup status and only enabled, compatible model names confirmed for the current grant and permitted by policy. The reserved Gemini record MUST keep its Google subject private. Reading the list MUST NOT send provider requests or modify access.

#### Scenario: An administrator checks the saved account

- **WHEN** a signed-in pilot administrator opens or reloads the account list before and after preparing a project model
- **THEN** the matching row distinguishes enrollment alone from configured public models and identifies the project and API billing mode
- **AND** the summary omits private identifiers, credentials, raw metadata and unapproved models

#### Scenario: A prerequisite is lost

- **WHEN** an account is paused, needs reauthentication, lacks current catalog evidence or has a disabled or incompatible source
- **THEN** its setup reports the applicable reason with no configured model names
- **AND** another provider, project, manual record, unapproved administrator or ordinary server cannot inherit the pilot summary

#### Scenario: Permission changes during a read

- **WHEN** the administrator, owner or approval changes while the summary is being assembled
- **THEN** the old authority cannot release the pending model list

### Requirement: The Gemini dashboard reconciles confirmation with stored state

After a submitted Gemini setup request settles, the dashboard SHALL refresh the account list even when the response is lost. The authorized row SHALL show localized setup details separately from account lifecycle and client key access. A stale, malformed or unauthorized summary MUST NOT assert a configured model. Recovery SHALL NOT automatically resubmit setup or sign-in.

#### Scenario: The confirmation reply is lost

- **WHEN** the server saves a model but the response fails in transit
- **THEN** the saved account and current model are visible after dismissing the dialog and after a reload without another confirmation
- **AND** model setup does not imply client assignment or successful generation

### Requirement: Gemini dashboard separates saved accounts from model setup

The pilot dashboard SHALL preview the selected source only after successful enrollment. It MUST verify the project label, declared API billing mode and exact public model against the original selection before offering a distinct confirmation. The operator MAY finish with the saved account alone. Only an explicit action on a current preview SHALL submit its single-use reference. The dashboard MUST distinguish preparation from client access and generation.

#### Scenario: An administrator reviews the selected model

- **WHEN** enrollment succeeds and the preview matches the selected project, billing mode and `gemini/<slug>`
- **THEN** the panel shows these values, the saved account and a choice to prepare the source or finish
- **AND** only a matching prepared result reports success and no second Google sign-in starts

#### Scenario: A preview expires or the form is closed

- **WHEN** the five-minute offer expires, the form closes, the provider changes or the administrator loses access
- **THEN** old references and late replies cannot enable a new confirmation
- **AND** the browser keeps references out of displayed data, URLs, persistent storage and query caches

### Requirement: Gemini setup failures preserve enrollment context

The dashboard MUST keep the saved account outcome visible when source preparation fails, show localized recovery without server diagnostics and distinguish a refused change from an unknown outcome. Neither a failed request nor a refresh SHALL resubmit confirmation. A recoverable refusal MUST require a fresh preview and a new explicit action before retrying.

#### Scenario: A conflict or assignment blocks preparation

- **WHEN** the source is disabled, conflicts with a mapping or is assigned to a client
- **THEN** the operator sees the reason alongside the saved account and can request a new preview without signing in again

#### Scenario: A response cannot be trusted

- **WHEN** a preview differs from the original selection, confirmation returns the wrong model or the connection is lost
- **THEN** no unverified model or success is displayed and no automatic write occurs

### Requirement: Gemini enrollment failures identify the recovery action

The Gemini API pilot SHALL preserve the reason for a changed dashboard session or unavailable approved route across owner verification and catalog discovery. The dashboard SHALL show localized guidance for known session, route, owner, project, model, quota and frequency failures. It MUST NOT display raw diagnostics, automatically restart sign-in or report a saved account on failure.

#### Scenario: An authorization check changes during sign-in

- **WHEN** Metis detects a session or route change during a protected enrollment step
- **THEN** the dashboard reports the corresponding cause rather than a different project or storage problem
- **AND** the attempt stops without a committed grant

#### Scenario: An operator recovers from a catalog refusal

- **WHEN** the provider rejects the grant or project, denies the selected model, reports a quota limit or throttles requests
- **THEN** the dialog explains the corresponding next action in the current locale
- **AND** refreshing choices clears consent and does not start another sign-in

#### Scenario: Project loading or confirmation fails

- **WHEN** a recognized session or capacity error occurs during project loading, or an unknown error occurs during confirmation
- **THEN** the dialog shows a fixed localized explanation and never interpolates the returned message, code or details

### Requirement: Gemini enrollment pilot configuration is private and revocable

An explicit Gemini API pilot SHALL require private, bounded, unambiguous local configuration for one deployment client, dashboard administrator, verified Google subject, project, billing mode, model list and permitted network route. The offline check MUST report only safe status and counts. The ordinary server MUST ignore pilot files. A missing, expired or changed approval MUST stop further use at the next authorization check.

#### Scenario: An operator validates configuration offline

- **WHEN** an operator checks a complete, current configuration
- **THEN** the check identifies the declared billing mode and model count without contacting a provider, opening a database connection, starting a server or exposing private values
- **AND** unsafe permissions, links, duplicate keys, invalid fields or ambiguous choices result in a fixed error and nonzero exit

#### Scenario: An administrator uses the configured pilot

- **WHEN** a signed-in administrator requests project choices
- **THEN** only the designated administrator receives the offer and the configured choices
- **AND** only the specified Google subject, project and model can authorize an initial catalog check

#### Scenario: Approval changes during enrollment

- **WHEN** the configuration is removed, replaced, expires or becomes unsafe before exchange or during catalog discovery
- **THEN** the next policy check refuses the old attempt and no account or model inventory is committed
- **AND** a replacement requires an explicit new pilot assembly

### Requirement: Gemini API consent uses an explicit project and model

An explicitly assembled Gemini API pilot SHALL advertise onboarding only to authenticated preset administrators with full account write access and a bound HTTPS dashboard session. The default assembly MUST omit the offer and dedicated routes. The add dialog SHALL accept only a server-provided project label and a model offered for that project. It MUST distinguish API billing from subscriptions and require fresh, explicit consent for catalog discovery after any selection change.

#### Scenario: An administrator chooses a project

- **WHEN** a signed-in administrator selects Gemini API in the add dialog
- **THEN** the form offers approved projects and their models, displays the selected billing mode and asks for permission to check the catalog
- **AND** neither the form nor its submission collects a manual account key, provider credentials or a Google project identifier

#### Scenario: The choice changes

- **WHEN** the administrator changes project, model or provider, closes the dialog or loses access
- **THEN** earlier consent cannot start another attempt and a late response cannot redirect the operator

#### Scenario: The server has no pilot

- **WHEN** the current provider list omits the offer or contains only a historical Gemini row
- **THEN** no dedicated action or request is made and existing provider controls remain available

### Requirement: Gemini pilot handoff stays bound to its approved session

An approved pilot SHALL resolve a short-lived opaque project reference against the initiating administrator's current policy. It MUST bind the selected model and verified Google owner to that session, reject replays and recheck approval before enrollment. The browser MUST receive only a trusted Google authorization link and a safe outcome. The callback query MUST stay out of application access logs and traces. Enrollment MUST NOT assign client keys or send generation requests.

#### Scenario: One administrator confirms and completes the check

- **WHEN** a matching Google reply returns before expiry and the selected project still permits the model
- **THEN** a single enrollment is committed and audited, and the dashboard reports the catalog check separately from client access

#### Scenario: The account, session or permission changes

- **WHEN** a second session presents a reference, the owner differs, policy changes or the reply is repeated
- **THEN** the attempt cannot write an account or initiate another exchange with the same code
- **AND** the dashboard reports a fixed message without upstream diagnostics or credentials

### Requirement: Gemini API owner consent is bound to one initiating session

An internal Gemini API owner flow SHALL use the deployment's own Google web client, a fixed HTTPS callback, PKCE S256, state and nonce. It MUST bind a selected project and optional expected Google subject to a bounded, single-use attempt belonging to one initiating session. A callback MUST NOT choose or replace the project, client or subject.

#### Scenario: An operator starts an owner check

- **WHEN** the server has a valid client, session binding and selected project
- **THEN** it returns a Google consent URL without a client secret, verifier, session identifier, subject or project parameter
- **AND** missing configuration, an invalid project and exhausted pending capacity fail before provider I/O

#### Scenario: A callback arrives more than once or in another session

- **WHEN** the session or state is wrong, the attempt has expired, or an earlier callback already claimed it
- **THEN** the callback fails before exchange and a different session cannot consume the valid attempt
- **AND** a matched denial, failed exchange or cancellation requires a fresh attempt

### Requirement: Gemini owner proof requires a signed identity for the same grant

The internal exchange SHALL use fixed Google endpoints, a permitted egress path, bounded responses, no redirects and a deadline. It MUST verify the ID token signature, issuer, audience, freshness, nonce, subject and access-token binding. It SHALL require a time-limited bearer grant, refresh token and exactly the requested scopes. It MUST keep credentials and diagnostics out of errors and rendered results.

#### Scenario: The owner consents

- **WHEN** Google returns a valid grant and signed identity for the initiating application and attempt
- **THEN** the internal result carries the verified subject, selected project and expiring grant with only a verified email as optional metadata
- **AND** the proof alone neither writes an account nor approves project costs, opens a model route or calls the model service

#### Scenario: The owner or grant cannot be verified

- **WHEN** the owner differs from the expected subject, or an identity, scope, token, endpoint response or egress check fails
- **THEN** no candidate is returned, the caller receives a fixed reason and the authorization code is never retried

### Requirement: Gemini API enrollment commits one verified grant and complete catalog

Internal Gemini API enrollment SHALL require a fresh Google owner proof and separate, current approval for metadata discovery for that subject, project, selected native model and enrollment target. It MUST read the complete catalog over authorized egress before writing. It SHALL commit the encrypted grant, expiry, project and generation inventory together only if the selected model supports generation. It MUST NOT generate content, create a source, grant spending authority or assign client keys.

#### Scenario: An approved project lists the model

- **WHEN** a signed owner grant remains current and the selected generation model appears in a complete list
- **THEN** the account and accepted generation models are stored together under the same grant and project
- **AND** the internal result identifies the stored generation without exposing credentials

#### Scenario: Approval or discovery fails

- **WHEN** consent is absent, mismatched or withdrawn, access expires, discovery fails, the model is missing, or a write fails
- **THEN** the caller gets a fixed reason and the original account and catalog remain intact
- **AND** no further catalog page is requested after a failed authorization check

### Requirement: Gemini API reconnect requires a specific existing generation

Gemini enrollment SHALL create a server-generated account key or explicitly reconnect the same verified subject, project and stored grant generation. It MUST reject ambiguous identity hints, stale targets and implicit project changes. Manual HTTP imports MUST NOT claim or overwrite a reserved Gemini API key. Both paths SHALL serialize identity checks with writes. A successful reconnect MUST preserve manual pauses and apply the existing lifecycle rules.

#### Scenario: A reconnect races another update

- **WHEN** two attempts target the same stored grant or both create the same owner
- **THEN** only one can commit and the delayed result cannot replace the winning grant or inventory

#### Scenario: Manual records or other providers share identity hints

- **WHEN** a manual Gemini row already names the subject or the same normalized email
- **THEN** enrollment requires manual resolution and does not replace the row or create a duplicate
- **AND** the same hints on Antigravity do not affect Gemini enrollment

#### Scenario: Manual import conflicts with a verified Gemini account

- **WHEN** a generic Gemini import uses a reserved account key or an email already held by a reserved account
- **THEN** the dashboard API returns HTTP 409 with `gemini_identity_conflict` and leaves both identity and catalog intact

#### Scenario: A paused owner reconnects

- **WHEN** the owner renews the selected paused grant with a different email
- **THEN** the same account receives fresh credentials and inventory while it stays paused and ineligible for serving

### Requirement: Gemini grants are bound to the exact stored Google subject

Gemini owner selection, source resolution, lease revalidation, conditional grant writes and catalog publication SHALL compare the stored Google subject captured for the grant, including a null subject. A stale operation MUST NOT acquire the changed record, publish a catalog, change its project or credentials or require a new sign-in. The comparison MUST NOT confer ownership or expose the subject in rendered leases or errors.

#### Scenario: An operation crosses a subject change

- **WHEN** only the stored subject changes after a Gemini lease or catalog attempt was prepared
- **THEN** the old selection, validation, synchronization and conditional writes fail even without a model filter
- **AND** a later valid observation for the new subject does not make the old grant usable again

#### Scenario: The subject stays the same

- **WHEN** the current Gemini owner renews credentials or updates a descriptive label
- **THEN** owner comparisons still match the exact subject and enforce the existing grant and project checks
- **AND** other providers keep their existing identity rules

### Requirement: Gemini model observations belong to one authorized project grant

An internal Gemini catalog refresh SHALL require explicit API approval for the selected project and its active, unexpired account grant. It MUST retrieve only bounded model metadata, verify authorization throughout pagination and publish only a complete list of canonical generation model IDs. It MUST NOT expose provider diagnostics, pagination tokens or credentials, enable a public source, or infer permission to generate from discovery.

#### Scenario: First refresh and later replacement

- **WHEN** an approved account without model observations completes discovery across multiple pages
- **THEN** the complete set of generation models becomes eligible for that account and project together
- **AND** a later complete list replaces it, including an explicit empty list

#### Scenario: Permission failure or incomplete refresh

- **WHEN** the provider rejects the grant or denies project access
- **THEN** previous model observations for that grant become ineligible
- **AND** a timeout, cancellation, temporary failure or invalid page alone cannot replace a prior successful list with partial results

#### Scenario: A grant or refresh is superseded

- **WHEN** the project or grant changes or another worker starts a newer observation during discovery
- **THEN** the delayed result cannot overwrite the current observation
- **AND** replacing the Gemini grant invalidates prior confirmation even if the project and refresh timestamp are identical

### Requirement: Provider model access is scoped to the current project

A project-scoped catalog lookup or selection SHALL require the requested project as well as the existing provider, account and grant checks. A change to the stored project MUST invalidate the old identity's model confirmation and pending synchronization in the same transaction. Lease revalidation, pinned ownership, credential rotation and sign-in rejection MUST compare the original project, including a missing project.

#### Scenario: An account changes projects

- **WHEN** a provider account switches from one project to another, gains a project or loses its project
- **THEN** its previous model proof SHALL stop authorizing requests until a fresh successful observation
- **AND** an old lease SHALL fail revalidation and conditional writes, even without a model filter

#### Scenario: The caller selects a project

- **WHEN** two projects offer different inventories or a permitted account is outside the requested project
- **THEN** discovery and selection SHALL use only the intersection of the project and permitted account scope
- **AND** a blank project constraint SHALL grant no access

#### Scenario: Concurrent and repeated project stamps

- **WHEN** two probes try to change the same credential generation from the same prior project
- **THEN** a delayed stamp SHALL NOT replace a different winning project
- **AND** a repeat of the winning stamp SHALL preserve its catalog evidence

### Requirement: Optional credential metadata stays serving-scoped

A provider account MAY store access expiry and a provider project id as non-secret serving metadata. A replacing import SHALL write or clear both values. The selected lease SHALL carry them without rendering them; the project id SHALL NOT appear on dashboard/API views. Backup version 1 SHALL preserve them while accepting historical rows without either field.

#### Scenario: Reimport clears stale metadata

- **WHEN** an identity with expiry/project is reimported without them
- **THEN** the same row clears both fields and retains one identity record

#### Scenario: Historical backup restores without metadata

- **WHEN** a legacy provider row omits both fields
- **THEN** restore accepts it and stores null metadata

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

### Requirement: The Cursor onboarding response renders numeric-safe usage only

The Cursor onboarding response SHALL carry the stored record's view, the
created flag, the previous lifecycle state, and a usage view limited to
billing-cycle bounds, plan usage amounts and percents, spend-limit amounts,
and the enabled flag. Upstream response text and any raw upstream payload
SHALL have no field on the response schemas.

#### Scenario: The usage view carries declared numeric facts only

- **GIVEN** an onboarding whose usage snapshot carries upstream text
  fields
- **WHEN** the response is rendered
- **THEN** the usage view reports the cycle bounds, plan and spend-limit
  numbers, and the enabled flag, and no upstream text appears in the body

### Requirement: The Cursor onboarding surface carries no credential material

No Cursor onboarding response, error envelope, validation failure, log
line, or audit detail SHALL carry the API key, any token value, stored
ciphertext, or upstream response text.

#### Scenario: Responses, logs, and audit stay credential-free

- **GIVEN** onboardings that succeed and that are refused
- **WHEN** the response bodies, captured application log lines, and audit
  rows are inspected
- **THEN** no API-key or token value and no upstream text appears on any of
  these surfaces

### Requirement: Cursor onboarding is access-gated and audited

Each completed Cursor onboarding SHALL write one
`cursor_provider_account_onboarded` audit event carrying the dashboard
actor, the provider/account-key target, and identity/lifecycle details
only. A request refused before a mutation SHALL write no provider-account
audit event.

#### Scenario: Refused requests leave no audit event

- **GIVEN** a principal without dashboard admin or write access
- **WHEN** the route is called
- **THEN** the answer is the permission envelope (403), no upstream call
  runs, nothing is written, and no provider-account audit event is recorded

#### Scenario: Completed onboardings are audited

- **GIVEN** a dashboard principal with admin and write access
- **WHEN** an onboarding completes
- **THEN** one audit event is recorded with the pair as target and the
  provider, account key, created flag, and previous state as details

### Requirement: Verified Cursor access and model inventory are indivisible

Both browser confirmation and personal-key import SHALL require a usable model inventory after owner, exchange and usage checks. Each success SHALL atomically replace just that owner's encrypted grant and observed IDs, including any automatic source changes. The response and protected account list SHALL expose the setup status, mapped public models and observation time. A generic import SHALL NOT assert model support.

#### Scenario: An owner reconnects with different models

- **WHEN** an existing owner successfully reconnects with a changed inventory
- **THEN** only the new IDs are associated with that grant, other owners retain their inventories and a paused account stays paused
- **AND** an opaque account reference remains stable across reconnects for request attribution

#### Scenario: Discovery or persistence fails

- **WHEN** discovery fails, approval expires before writing, or any part of persistence fails
- **THEN** no success audit is emitted and the previous account, observation and configuration remain intact
- **AND** an upstream catalog failure returns the fixed `cursor_catalog_unavailable` error

#### Scenario: An account cannot supply models

- **WHEN** an account is inactive, its grant is expired or unobserved, or its mappings are unusable
- **THEN** the account view indicates the reason and lists no routable models for that account

### Requirement: Accounts exposes provider navigation and saved counts

Accounts SHALL offer an accessible provider selector above the account lists for administrators with inventory access. It SHALL show all records, ChatGPT / Codex and every registered provider with stored counts derived from the corresponding authorized lists. Counts MUST NOT imply routing or client availability. Provider selection SHALL survive reload and browser history, preserve existing selection and sign-in links, and MUST NOT start authentication or model requests.

#### Scenario: An administrator switches provider

- **GIVEN** 224 Codex records, one Grok record and an empty Gemini inventory
- **WHEN** an administrator opens Accounts
- **THEN** the selector shows 225 total, 224 Codex, one Grok and zero Gemini above the lists
- **AND** choosing Grok shows only Grok, without Codex details, routing diagnostics or usage-reset-credit requests
- **AND** returning to Codex restores the selected account if still present

#### Scenario: Search and history

- **WHEN** the administrator searches by displayed identity and switches providers
- **THEN** only matching records from the selected scope are listed, and the saved counts stay independent of the search
- **AND** search text stays out of URLs and persistent preferences, while the provider remains in the URL
- **AND** an unknown provider parameter safely falls back to the default view

#### Scenario: Searching does not select other accounts

- **WHEN** a search excludes the currently displayed Codex account
- **THEN** the page MUST NOT automatically select or request reset credits for another matching account until the operator chooses it

#### Scenario: An alias is changed while searching

- **WHEN** a successful Codex alias update removes the edited account's only match with the search
- **THEN** the search clears and the edited record stays selected

#### Scenario: Partial or inaccessible inventory

- **WHEN** an inventory is pending, inaccessible or fails to refresh
- **THEN** the page MUST NOT present an unknown count as zero or publish a complete total
- **AND** cached provider rows and counts are hidden after permission loss or retrieval failure, other authorized accounts remain accessible, and a failed read offers retry

### Requirement: Provider views explain the next available action

A provider-only view SHALL display that provider's applicable actions and distinguish an empty inventory, no search matches and unavailable onboarding. Only the currently authorized and offered provider flow MAY be opened from the selected group. Legacy rows remain readable under the existing permissions.

#### Scenario: Gemini is visible but enrollment is unavailable

- **GIVEN** the dashboard has no Gemini enrollment offer
- **WHEN** an administrator selects Gemini with no stored Gemini records
- **THEN** the view names Gemini, explains that adding it is unavailable here and omits unrelated Grok and Cursor actions

#### Scenario: The selected group offers enrollment

- **WHEN** an authorized writer opens the add action in a specific supported group
- **THEN** the form opens on that provider, preserving all existing onboarding checks and explicit user actions
- **AND** switching groups cannot carry checked Codex rows or pending destructive confirmations to another provider

### Requirement: Current provider issues open the matching account records

Accounts SHALL filter the authorized inventory by reauthentication, rate limit, exhausted quota, expired Codex subscription (UTC), blocked account or model source problem. Each account SHALL count once in the union. Saved counts SHALL remain independent. Historical login attempts, manual pauses and automatic Grok renewal progress alone MUST NOT count as current problems.

#### Scenario: An operator selects a reason

- **WHEN** the operator selects a current issue count
- **THEN** the page shows only that group's rows, clears previous search, plan, status and bulk selection, and keeps the reason in the URL
- **AND** subsequent text search narrows the current group, clearing the reason returns to the provider inventory and switching providers clears the reason
- **AND** no automatic sign-in, arbitrary Codex selection or credit check starts from opening the group

#### Scenario: Reasons overlap

- **GIVEN** one Codex account with both an expired subscription and a reauthentication requirement and one rate-limited Codex account
- **WHEN** the records are classified
- **THEN** the union contains two rows, and the reauthentication, expiration and rate-limit filters each contain one row
- **AND** the stored lifecycle determines the overview match when distinct from the displayed quota status

#### Scenario: Active provider with incomplete setup

- **WHEN** an active provider row has a current setup rejection or a disabled or unconfigured source
- **THEN** the page separates reauthentication from source configuration and shows the applicable reason for that provider
- **AND** hidden Gemini setup, an ongoing synchronization and inactive historical rows do not contribute source failures

#### Scenario: Grok renewal progress is selectable

- **WHEN** the operator opens `issue=renewing` or `issue=retry` for Grok
- **THEN** only matching active rows appear, with separate progress counts outside the attention union and a read-only refresh action
- **AND** waiting rows show the earliest retry time and neither progress nor manual sign-in offers catalog synchronization

#### Scenario: Inventory becomes incomplete

- **WHEN** the page lacks the required data or the operator loses access
- **THEN** it withholds incomplete counts, hides inaccessible rows and keeps the current error and recovery affordance visible
- **AND** an empty issue group cannot fall back to showing or selecting healthy records

### Requirement: Gemini pilot verifies local operator eligibility before launch

The private Gemini launcher SHALL apply the same local gates to `preflight` and `serve`. It MUST require a current permit, isolated deployment, readable store and its designated active preset administrator with a local password, no pending password change and admission under the stored local sign-in policy. It MUST reject missing or unknown policy. Refusals MUST identify the failed stage in Russian without private values or raw diagnostics.

#### Scenario: An administrator checks the private installation

- **WHEN** the administrator runs `preflight` with the approved installation
- **THEN** it reads only local prerequisites and reports `local_checks_passed`, the declared billing mode and model count
- **AND** it opens no listener, initiates no authentication or remote request, and makes no database or access changes

#### Scenario: Only emergency sign-in is allowed

- **WHEN** the local policy permits only emergency accounts and the named operator lacks the designation or a configured second factor
- **THEN** both commands refuse before starting a server, even if a different qualifying emergency administrator exists
- **AND** a qualifying designated operator can pass the local policy gate

#### Scenario: Settings or operator change after preflight

- **WHEN** the deployment, operator, policy or permit no longer qualifies before `serve`
- **THEN** launch independently checks the current state and refuses
- **AND** the permit-only `check` command remains independent of the installation and its database

### Requirement: Gemini pilot administrators manage catalog visibility from the account row

The HTTPS pilot dashboard SHALL offer the catalog dialog only on active configured Gemini enrollments with current administrator, account, key-read and key-assignment permissions. It SHALL use only existing client keys and prepared public model names. The dialog MUST separate temporary private discovery from ordinary assignments, generation and spending. Opening the form MUST NOT grant access, alter client policy or call Google.

#### Scenario: An administrator chooses a model for one client

- **WHEN** the administrator selects a key and model and requests a preview
- **THEN** the panel checks the returned project label, billing mode, public name and five-minute preview against the choice
- **AND** only an explicit confirmation of that review can enable private discovery for up to fifteen minutes

#### Scenario: Access or selection changes

- **WHEN** the operator changes the choice, closes the dialog, loses eligibility or receives a mismatched or expired preview
- **THEN** the previous review and late responses cannot confirm a grant
- **AND** the panel keeps references out of displayed data, URLs, persistent storage and query caches

#### Scenario: An operator withdraws visibility

- **WHEN** an administrator selects an existing key, including after reopening the dialog, and explicitly confirms withdrawal
- **THEN** the dashboard requests key-wide pilot revocation separately from model preview and reports the verified outcome
- **AND** a missing or untrusted mutation reply shows an unknown outcome without automatic retry

#### Scenario: The operator checks private discovery

- **WHEN** the selected grant is confirmed
- **THEN** the localized panel identifies the client, model, time limit and private catalog path for verification using the client
- **AND** an ordinary installation or unauthorized view exposes no pilot control or additional key inventory request

### Requirement: Gemini pilot renewal targets one expired enrollment

An explicitly configured HTTPS pilot SHALL allow its designated administrator to renew a selected Gemini enrollment only with a current permit explicitly allowing reconnect, a verified matching subject, the same project, a permitted model and fresh user consent. The action MUST be limited to a reauthentication-required row or an active row with expired or missing expiry. An ordinary installation or a permit omitting renewal MUST NOT offer the action.

#### Scenario: An operator renews an expired grant

- **WHEN** the administrator requests renewal from an eligible row, selects the approved project and model, consents and completes Google authorization for the same owner
- **THEN** the pilot updates that row and its confirmed inventory atomically, retaining its local key and history reference
- **AND** the dashboard reports renewal and refreshes the list without creating a source, enabling generation or assigning a client key

#### Scenario: The target is unavailable or changes

- **WHEN** the selected account, grant generation, project, verified subject, eligible state, session or permit changes before authorization or commit
- **THEN** the pilot refuses the stale attempt without replacing the grant, clearing a pause or creating a duplicate
- **AND** a failure or lost result cannot start another sign-in automatically

#### Scenario: The operator starts a different operation

- **WHEN** a caller swaps a renewal selection with a new enrollment selection, changes session, omits consent or reuses a consumed selection
- **THEN** the pilot refuses the handoff and does not infer a target by matching an email
- **AND** the interface keeps the administrator's selection separate from private owner identifiers and credentials

### Requirement: Gemini catalog refusals identify the recovery action

The authorized pilot account list SHALL distinguish a current rejected Google authorization from a denied Gemini project. Both refusals MUST withhold model names and private catalog visibility. The dashboard SHALL localize the action and classify each affected row once, without starting an operation during a read.

#### Scenario: Authorization rejected during a catalog refresh

- **WHEN** the current Gemini catalog attempt receives a Google rejection of the active credential
- **THEN** its publication also marks that same grant as requiring sign-in, and the dashboard identifies the rejected authorization under reauthentication
- **AND** only an eligible account with a current renewal permit can offer explicit sign-in for the same owner

#### Scenario: Google denies the project

- **WHEN** the catalog reports a project access denial, including an embedded denial
- **THEN** the account retains its lifecycle and the dashboard directs the operator to check project permissions and API enablement under model setup
- **AND** a later complete authorized refresh replaces the refusal, while a temporary provider failure alone preserves an existing valid inventory

#### Scenario: A late refusal is no longer current

- **WHEN** a newer attempt wins, the owner grant changes or an operator pauses the account before the refusal is published
- **THEN** the old refusal cannot change the new observation or require sign-in for that account

### Requirement: Gemini pilot administrators can refresh a saved model catalog

The designated HTTPS pilot administrator SHALL be able to request one metadata-only check for the selected active, unexpired enrollment. A check MUST require explicit confirmation, a current session-bound row reference and the same approved owner, project and egress route. It MUST NOT start sign-in, generation, source configuration or client assignment. The ordinary installation MUST omit the action and route.

#### Scenario: An operator checks a saved account

- **WHEN** the administrator requests a catalog check on an eligible row
- **THEN** only that account is checked, and the dashboard reads back its stored setup and reports the permitted model count or an empty result
- **AND** the response and audit exclude raw provider diagnostics, private identifiers, credentials, pagination tokens and unapproved model names

#### Scenario: A selection becomes stale or loses authorization

- **WHEN** the selection is stale, the session, grant, route or approval changes, or a concurrent check owns the account
- **THEN** the operation cannot overwrite newer evidence or publish unauthorized results, and further pages require a fresh authority check
- **AND** a failure or cancellation releases the account for a later authorized check

#### Scenario: A catalog check returns a refusal or the reply is lost

- **WHEN** the check fails or the browser cannot determine its outcome
- **THEN** the dashboard re-reads the saved list and reports a localized reason or uncertain delivery without repeating the operation
- **AND** opening the page, changing filters and reloading the account list do not initiate checks
