## ADDED Requirements

### Requirement: Overlapping bridge cleanup shares the API-key release

When detach, draining terminal handling or abort cleanup overlap on one HTTP bridge turn, the bridge MUST perform a single successful release of that turn's API-key reservation. Cancellation of a waiter MUST NOT interrupt the in-flight write. Cleanup MUST retain a failed release for later recovery and defer account health until settlement. Independent reservations MUST remain independent.

#### Scenario: A terminal arrives during detachment

- **WHEN** a terminal handler encounters the draining turn while its release is waiting for storage
- **THEN** both handlers wait for the same release, and the limit changes once for that reservation alone
- **AND** cancellation of a waiting handler propagates after the protected work completes

#### Scenario: Detach is cancelled after taking ownership

- **WHEN** the downstream detach task is cancelled while releasing the account slot or the reservation
- **THEN** cleanup MUST finish releasing the turn and retire the session if it has no other owners before propagating cancellation
- **AND** a session with another active owner stays open

#### Scenario: A replay detaches outside pending ownership

- **WHEN** a caller cancels detachment of a durable replay while its local reservation is being released
- **THEN** detachment MUST finish the release and clear replay ownership before propagating cancellation

#### Scenario: An abort release fails

- **WHEN** storage raises before the release commits
- **THEN** the reservation and its pending health updates remain recoverable
- **AND** a later detach can reclaim the abandoned release and apply deferred health once after success
- **AND** cancellation during a successful reclaim only propagates after the abandoned claim is cleared
