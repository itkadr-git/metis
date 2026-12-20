## ADDED Requirements

### Requirement: Identity-to-record mapping

The scheduler core SHALL map each `reauth_required` Metis account to at most one internal autologin record per tick, preferring the onboarding marker account ID and otherwise a unique case-insensitive registry-email match among records without a marker. Unmatched and ambiguous accounts SHALL be skipped with counted reasons, and accounts without `reauth_required` status SHALL never be considered for enqueueing.

#### Scenario: Onboarding marker binds the record

- **WHEN** a reauth-required account's ID equals an autologin record's onboarding marker account ID
- **THEN** that record is the only mapping candidate for the account

#### Scenario: Email fallback for unowned records

- **WHEN** no record carries a marker for the account and exactly one unowned record holds the same email case-insensitively
- **THEN** that record is mapped

#### Scenario: Missing identity

- **WHEN** a reauth-required account has no matching autologin record
- **THEN** the tick enqueues nothing for it and counts it as unmapped

#### Scenario: Ambiguous identity

- **WHEN** several records carry the same marker account ID or several unowned records share the account email
- **THEN** the tick enqueues nothing for the account and counts the match as ambiguous

#### Scenario: Non-reauth accounts are ignored

- **WHEN** a listed account is active, rate limited, quota exceeded, paused, or deactivated
- **THEN** the tick does not enqueue any record for it

### Requirement: Enqueue-only eligibility with claim-gate respect

The scheduler core SHALL write only to the existing durable autologin queue and SHALL NOT claim attempts, heartbeat, finish attempts, or start a browser. Within one tick it SHALL enqueue a mapped record only when the record has complete sign-in credentials, no halt flag, a failure count below the claim failure budget, no active attempt, no cooldown remaining from its last attempt, and no existing queue entry; duplicate suppression SHALL keep one queue entry per record.

#### Scenario: Eligible record joins the queue

- **WHEN** a reauth-required account maps to a record with complete credentials and no gate blocking it
- **THEN** the record is appended to the existing autologin queue

#### Scenario: Cooldown defers re-enqueue

- **WHEN** the mapped record's last attempt is within the claim retry gap
- **THEN** the tick does not enqueue it and counts it as cooling down

#### Scenario: Duplicate suppression

- **WHEN** the mapped record already has a queue entry or an active attempt
- **THEN** the tick does not enqueue it again and counts the skip

#### Scenario: Scheduler never drives attempts

- **WHEN** any tick runs against the autologin store
- **THEN** no attempt claim, heartbeat, or finish call is made and no browser process is started

### Requirement: Bounded per-tick work

Each tick SHALL examine at most a fixed number of Metis accounts and SHALL write at most a fixed number of queue entries. Truncation SHALL be reported in the tick result, and work beyond a budget SHALL remain available to later ticks.

#### Scenario: Scan budget truncates deterministically

- **WHEN** the listed accounts exceed the scan budget
- **THEN** the tick examines the first accounts in a deterministic order, reports the truncation, and counts the accounts it did not examine

#### Scenario: Enqueue budget bounds queue writes

- **WHEN** more eligible records remain than the enqueue budget
- **THEN** the tick writes only that many entries and counts the rest as deferred

### Requirement: No secret disclosure

The tick result and scheduler logs SHALL contain only autologin record numbers, counts, and skip reasons; they SHALL NOT contain emails, passwords, TOTP secrets, refresh tokens, or any credential material.

#### Scenario: Report without secrets

- **WHEN** a tick maps accounts holding stored credentials
- **THEN** the tick result and every log line contain no credential or email values

### Requirement: Dormant until wired

The scheduler core SHALL be a library surface with an async tick and SHALL NOT be started by the application lifespan in this change.

#### Scenario: Import has no side effects

- **WHEN** the application starts with this change applied
- **THEN** no scheduler task is created and the autologin queue is modified only by explicit tick calls
