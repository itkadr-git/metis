## MODIFIED Requirements

### Requirement: Queue-draining attempt launcher

The supervisor SHALL claim at most one queued record per drain through `LocalAutologinStore.claim_attempt` with `manual=False`. Each drain SHALL inspect at most 25 candidates in queue order. A truncated all-blocked scan SHALL resume with the first deferred candidate on the next eligible drain. Only a successful claim removes an item. The supervisor MUST preserve the single-attempt, cooldown, halt and failure gates.

#### Scenario: Oldest queued record is claimed first

- **WHEN** the queue holds more than one eligible record
- **THEN** the drain claims the oldest queued record and leaves the rest queued in order

#### Scenario: Gate-bounced entries stay queued

- **WHEN** the first queued entries are bounced by a claim gate (halt, exhausted failure budget, or incomplete credentials) while a later entry passes
- **THEN** the drain keeps the bounced entries queued in order, starts the passing record's worker, and reports the bounced record numbers

#### Scenario: Drain is suppressed while an attempt is active

- **WHEN** any sign-in attempt is currently active
- **THEN** the drain claims nothing, starts nothing, and leaves the queue unchanged until the active attempt ends

#### Scenario: Bounded candidate scan

- **WHEN** more queue entries than the fixed per-drain candidate budget are bounced
- **THEN** the drain examines only that fixed number of entries and leaves the rest untouched for the next drain

#### Scenario: Drained attempts use the automatic claim gates

- **WHEN** the drain claims a record whose halt flag or failure budget would stop an automatic attempt
- **THEN** the record is bounced exactly as a manual=False claim requires and no worker is started for it

#### Scenario: The first page is blocked

- **GIVEN** 25 blocked entries followed by an eligible entry
- **WHEN** two eligible drains run
- **THEN** the second reaches the deferred entry even after removal of an earlier blocked record
- **AND** the durable order of blocked records is preserved

#### Scenario: Timing gates and cancellation

- **WHEN** automatic claims are attempted before and at the 90-second global interval or 30-minute per-record interval
- **THEN** the earlier claim is denied and the boundary claim is eligible if all other gates pass
- **AND** a global wait never changes the next eligible record

#### Scenario: A pending worker is cancelled before startup

- **WHEN** the owner cancels an attempt before the worker coroutine first runs
- **THEN** its lease is released, the cancellation consumes no failure and a late outcome cannot settle a replacement

#### Scenario: An unreadable credential file belongs to one record

- **WHEN** a single record's stored credentials cannot be decrypted
- **THEN** the scheduler and drain skip that record without disclosing its contents or preventing a healthy record from starting
