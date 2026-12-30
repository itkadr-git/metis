# Spec Delta

## ADDED Requirements

### Requirement: Resume failure before prompt submission is retryable

If Copilot session resume fails before prompt submission, the adapter SHALL return `copilot_resume_unavailable`, SHALL NOT send a prompt, abort or delete the session, or increment its turn count. The owned session SHALL remain active so a later resume can proceed without duplicating a user message. Application authorization errors SHALL retain their existing response.

#### Scenario: Resume recovers without duplicate work

- **GIVEN** an active owned session whose next resume raises a connection error
- **WHEN** the turn is attempted and a later resume succeeds
- **THEN** the failed attempt sends no prompt and leaves the session active, and the later attempt sends it once and records one turn

### Requirement: Unconfirmed send disables the session without replay

After prompt submission begins, an SDK exception SHALL produce `copilot_turn_unconfirmed`. The adapter SHALL attempt abort and deletion independently, then mark the owned session cancelled with that error even if cleanup fails. It SHALL NOT replay the prompt, increment the turn or replace usage. Later turns SHALL stop before runtime work; repeated cancellation SHALL NOT resume.

#### Scenario: Cleanup failure cannot revive an unconfirmed turn

- **GIVEN** a session whose send raises a connection error and whose abort also fails
- **WHEN** the failure is settled
- **THEN** deletion is still attempted, durable state is cancelled with `copilot_turn_unconfirmed`, no turn is added and a later turn cannot resume the session

### Requirement: Owner usage exposes terminal lifecycle without content

Owner session usage SHALL include the durable lifecycle `state` alongside the existing safe error, timestamps and metrics. It SHALL NOT include prompt or assistant content. An unconfirmed session SHALL be distinguishable from an active or normally cancelled session without claiming that the remote turn succeeded or failed.

#### Scenario: Unconfirmed history remains explicit

- **WHEN** the owner reads usage after an unconfirmed send
- **THEN** the session reports `state=cancelled` and `lastError=copilot_turn_unconfirmed` with its previous metrics and no content
