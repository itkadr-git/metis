## ADDED Requirements

### Requirement: Primary pending records join the bounded queue

The relogin tick SHALL enqueue `onboarding=pending` records with complete credentials and an expired retry cooldown through the existing bounded enqueue budget. Queued, active, cooling-down, halted, failure-exhausted and credential-incomplete records SHALL remain excluded. Claim gaps and the single-active rule SHALL remain enforced by the store.

#### Scenario: A migrated pending record starts

- **GIVEN** a complete pending record with no queue entry and no active attempt
- **WHEN** its retry cooldown has expired and the scheduler ticks
- **THEN** it is appended to the durable queue and later claimed through the ordinary gates

#### Scenario: Pending eligibility is preserved

- **WHEN** a pending record is queued, active, cooling down, halted, over the failure budget or missing credentials
- **THEN** the scheduler does not add or duplicate a queue entry

### Requirement: Stale active states are recovered without a fresh lease

Startup reconciliation SHALL also find active-looking states whose heartbeat is older than the active lease even when `current_attempt` is absent. It SHALL apply the same targeted browser cleanup and cancelled settlement without incrementing failures. A cleanup failure SHALL preserve the active gate.

#### Scenario: A stale running record has no current lease

- **GIVEN** a `running` record whose heartbeat is older than the active lease and whose attempt marker is stale
- **WHEN** startup reconciliation runs
- **THEN** only that record's owned containers are removed and its state becomes `failed/cancelled` without a new failure
