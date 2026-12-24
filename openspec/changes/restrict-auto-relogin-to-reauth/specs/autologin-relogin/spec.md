# autologin-relogin delta

## MODIFIED Requirements

### Requirement: Automatic queue is limited to reauthentication

The relogin tick SHALL enqueue only records mapped to a `reauth_required` Metis account. Primary `onboarding=pending` records SHALL NOT be enqueued automatically, regardless of credential completeness or retry cooldown. An explicit operator-started sign-in remains available through the existing manual attempt path.

#### Scenario: A primary pending record is left untouched

- **GIVEN** a complete primary pending record with no queue entry and no active attempt
- **WHEN** its retry cooldown has expired and the scheduler ticks
- **THEN** no queue entry is added and no browser attempt is started automatically

#### Scenario: Reauthentication still starts

- **GIVEN** a record mapped to a `reauth_required` Metis account and eligible through the ordinary gates
- **WHEN** the scheduler ticks
- **THEN** only that reauthentication record is appended to the durable queue
