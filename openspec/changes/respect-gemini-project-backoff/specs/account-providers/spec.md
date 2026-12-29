## MODIFIED Requirements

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

## ADDED Requirements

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
