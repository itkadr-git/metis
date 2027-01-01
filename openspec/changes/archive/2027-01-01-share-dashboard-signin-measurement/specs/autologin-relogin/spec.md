## ADDED Requirements

### Requirement: Dashboard ranges share one sign-in measurement

The three ranges of one published dashboard generation SHALL share current account summaries, routing and sign-in totals. The internal coverage scan MUST read the registry and queue at most once each, outside the request event loop. Each generation MUST measure anew. Period-specific traffic MUST retain its own window. The measurement MUST NOT change queue state, sign-in decisions, permissions or routing.

#### Scenario: An operator compares dashboard ranges

- **WHEN** sign-in state changes after the first measurement in a generation
- **THEN** the 1-day, 7-day and 30-day views show the same current accounts and pool values while their activity reflects each range
- **AND** the next published generation reflects the change

#### Scenario: The registry contains many records

- **WHEN** a background generation includes mixed providers and unreadable individual records
- **THEN** a single registry and queue read suffices for all three ranges, with existing provider filters and per-record classifications
- **AND** unrelated requests can progress during the local scan

#### Scenario: One collection fails to read shared state

- **WHEN** a sign-in measurement returns `read_error`
- **THEN** all ranges show that status for the generation and wait until the next collection to retry
- **AND** connector mode performs no internal scan

#### Scenario: Large overview responses are prepared

- **WHEN** the collector converts each period to its published representation
- **THEN** other ready work on the event loop can progress between periods and readers see only a complete generation

#### Scenario: Collection is cancelled during a local read

- **WHEN** the owner cancels a generation with a sign-in scan in progress
- **THEN** it retains ownership until the scan settles and propagates cancellation without publishing a partial generation
