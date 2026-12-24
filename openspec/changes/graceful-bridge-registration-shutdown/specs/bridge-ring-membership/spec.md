# bridge-ring-membership Delta

## ADDED Requirements

### Requirement: Registration stops cooperatively during graceful shutdown

Graceful shutdown MUST stop bridge-ring registration through the existing lifespan stop latch before using cancellation. An in-flight registration database commit and connection close MUST be allowed to finish within the existing shared shutdown deadline. Periodic heartbeat and maintenance owners MUST stop concurrently rather than waiting for a blocked registration. If registration remains unfinished when that deadline expires, shutdown MUST cancel it as a bounded fallback and report the owner as undrained.

#### Scenario: SIGTERM arrives during registration commit

- **WHEN** the replica is committing its bridge-ring registration as graceful shutdown begins
- **THEN** the stop latch requests registration shutdown without immediately cancelling the commit
- **AND** periodic owners begin stopping concurrently
- **AND** registration finishes its database teardown without a pool-close cancellation error

#### Scenario: Registered replica is idle

- **WHEN** registration has completed and its task is waiting for the lifespan stop latch
- **THEN** setting the latch finishes the registration task promptly without a cancellation delay

#### Scenario: Registration ignores cooperative stop

- **WHEN** registration remains blocked beyond the shared shutdown deadline
- **THEN** shutdown cancels it as a fallback
- **AND** the shutdown result reports that registration did not drain
