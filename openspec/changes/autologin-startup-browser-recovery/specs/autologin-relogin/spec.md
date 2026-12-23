## ADDED Requirements

### Requirement: Startup recovers stale browser ownership

Before the relogin scheduler starts, the supervisor SHALL reconcile a durable active attempt left by a replaced process. It SHALL remove only browser containers matching the attempt's record and the Metis owner label, then finish that attempt as `failed/cancelled` without consuming a failure. If cleanup fails, the attempt SHALL remain active and no replacement attempt SHALL start. Startup without a durable active attempt SHALL NOT remove browsers.

#### Scenario: A stale browser is recovered

- **GIVEN** a durable active attempt and its stale Metis-owned browser after process replacement
- **WHEN** startup reconciliation runs
- **THEN** only that record's labelled containers are removed and the attempt ends as cancelled without a new failure

#### Scenario: Cleanup fails closed

- **GIVEN** the same stale attempt but a failing Docker cleanup
- **WHEN** startup reconciliation runs
- **THEN** the attempt remains active and no replacement attempt is started

#### Scenario: No durable attempt exists

- **WHEN** startup reconciliation runs without an active durable marker
- **THEN** no container cleanup is invoked and unrelated browsers remain untouched
