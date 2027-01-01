## ADDED Requirements

### Requirement: Pool attention explains unavailable automatic sign-in data

The card SHALL show the four recovery groups only when measured and reconciled with reauthentication. It SHALL retain routing counts, provider metrics and recovery links. Every locale SHALL distinguish connector mode, read failure and incomplete coverage. Explicitly unavailable coverage MUST NOT show sign-in blockers, reasons or console counts. Console totals SHALL reconcile separately to action and error records.

#### Scenario: An operator sees missing measurements

- **WHEN** the server identifies `connector` or `read_error` coverage
- **THEN** the card explains that cause and keeps the account counts and actions visible without reporting missing credentials or empty queues

#### Scenario: A legacy or incomplete breakdown would mislead

- **WHEN** any of the four counts is absent, their sum differs from reauthentication or a legacy all-zero payload gives no evidence that collection ran
- **THEN** the card explains the missing breakdown, suppresses its details and keeps any separately evidenced, reconciled console totals

#### Scenario: Counts are measured and reconcile

- **WHEN** the server supplies reconciled measured counts including zeros, or a consistent legacy breakdown with evidence of a measurement
- **THEN** the card displays those groups, including the zero values, without filling in missing optional details

#### Scenario: A delayed snapshot has measured data

- **WHEN** the snapshot is stale but supplies a valid measured breakdown
- **THEN** the card retains those counts and the page indicates delayed data through the existing freshness notice
