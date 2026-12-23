## MODIFIED Requirements

### Requirement: Bounded per-tick work

Each tick SHALL examine at most a fixed number of Metis accounts and SHALL write at most a fixed number of queue entries. Truncation SHALL be reported in the tick result, and work beyond a budget SHALL remain available to later ticks. A truncated scan SHALL advance a deterministic cursor so that successive ticks examine the remaining accounts instead of repeatedly selecting the same prefix. The cursor MAY reset on scheduler restart.

#### Scenario: Scan budget truncates deterministically

- **WHEN** the listed accounts exceed the scan budget
- **THEN** the tick examines the first accounts in a deterministic order, reports the truncation, and counts the accounts it did not examine

#### Scenario: Later tick reaches the deferred account

- **GIVEN** an eligible reauthentication account is beyond the first bounded scan prefix
- **WHEN** a later scheduler tick runs with the same account ordering
- **THEN** the scan cursor reaches that account and its mapped record remains eligible for enqueueing

#### Scenario: Enqueue budget bounds queue writes

- **WHEN** more eligible records remain than the enqueue budget
- **THEN** the tick writes only that many entries and counts the rest as deferred
