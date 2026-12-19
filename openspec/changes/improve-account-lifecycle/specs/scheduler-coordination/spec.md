## ADDED Requirements

### Requirement: Account lifecycle model refresh wake-up

The model refresh scheduler SHALL expose an in-process wake-up for account import and reactivation. A wake-up SHALL prompt one refresh pass without bypassing leader election. Repeated wake-ups while a pass is running or pending SHALL be coalesced, and scheduler shutdown SHALL remain prompt and shall not leave an additional background task behind.

#### Scenario: Account lifecycle wakes model refresh

- **WHEN** an account is successfully imported or reactivated
- **THEN** the model refresh scheduler begins a leader-gated refresh without waiting for the next periodic timeout

#### Scenario: Concurrent wake-ups coalesce

- **WHEN** multiple account lifecycle events occur while a model refresh is active or pending
- **THEN** the scheduler does not create overlapping refresh loops or unbounded background tasks
