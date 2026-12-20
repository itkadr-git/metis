## MODIFIED Requirements

### Requirement: The provider account store stays out of routing

The provider account store and the provider serving pool SHALL NOT be read
or written by request routing or by the existing account-selection
machinery. The serving pool is an unactivated replica-local increment: no
HTTP route, dashboard surface, or LoadBalancer code path SHALL import or
consult it, and activating it for a provider SHALL be a separate provider
integration change. Creating, replacing, or deleting store records SHALL NOT
change routing or selection behavior.

#### Scenario: Store mutations leave routing untouched

- **GIVEN** the running proxy with its existing account pool
- **WHEN** provider account records are upserted, replaced, or deleted
- **THEN** no routing or selection code path consults the store, and the
  selection behavior is unchanged

#### Scenario: The serving pool stays unactivated

- **GIVEN** the running proxy with its existing account pool
- **WHEN** requests are routed and accounts are selected
- **THEN** no routing or selection code path imports or consults the serving
  pool, and the ChatGPT LoadBalancer behavior is unchanged

## ADDED Requirements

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

Selection and health state SHALL be replica-local: the pool's rotation and cooldown tables SHALL live in its memory, keyed by the (provider, account key) identity, and SHALL never be written to the store. Selection SHALL follow least-recently-served order under the injected clock, with a per-selection ordinal and account-key fallback making it deterministic. The stored `last_refresh` timestamp SHALL NOT be used as a usage signal.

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

A reported transient, rate-limit, or quota failure SHALL cool down only the
reported identity on this replica. The first failure SHALL apply the failure
kind's weighted base delay, each further failure without an intervening
success SHALL multiply the delay by the backoff factor, and the delay SHALL
be capped at a maximum. An expired cooldown SHALL restore eligibility under
the injected clock, and cooldowns of one provider SHALL never affect another
provider's record for the same account key.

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
