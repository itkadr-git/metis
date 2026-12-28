## ADDED Requirements

### Requirement: Parked owner challenges require explicit intervention

Automatic scheduling and nonmanual claims SHALL refuse parked attempts even after the retry gap and even if an old record lacks a halt flag. A newly parked attempt SHALL retain the last owner-facing step, halt automatic retries and consume no failure. An explicit manual start SHALL remain possible through the ordinary ownership checks.

#### Scenario: An email challenge times out

- **WHEN** a browser waits for an email code and reaches its owner timeout
- **THEN** the attempt closes as parked with step `email_code`, the failure counter is unchanged and the next automatic tick cannot restart it

#### Scenario: An email wait is cancelled or interrupted

- **WHEN** an operator ends the current email wait, the browser fails during that wait, or startup recovers an interrupted email challenge
- **THEN** the record remains parked at `email_code` without consuming a failure or scheduling another attempt

#### Scenario: An older email challenge lacks a halt flag

- **WHEN** a failed or expired owner wait still has step `email_code` and no halt flag
- **THEN** the planner and queue refuse an unattended start even after cooldown and the console shows the manual hold

#### Scenario: A legacy parked record is already queued

- **WHEN** the queue contains an old `parked` record with no halt and the retry gap has elapsed
- **THEN** the automatic claim refuses it and the operator can still resume explicitly

### Requirement: Pool status distinguishes routing and sign-in records

The overview SHALL show rate-limited accounts and reauthentication accounts still routable. It SHALL distinguish running, queued, cooling-down, stopped and missing sign-ins and count current email challenges and provider blocks. All locales SHALL separate console alerts from current pool problems. Each alert SHALL count once under reauthentication, active, rate-limited or other records, retaining the original console totals.

#### Scenario: Historical alerts overlap functioning accounts

- **WHEN** the console includes parked or failed attempts on active and rate-limited accounts and records outside the Codex pool
- **THEN** the dashboard shows their separate contribution to console totals without treating them as current reauthentication requirements

#### Scenario: Reauthentication and routability overlap

- **WHEN** 14 of 224 accounts require sign-in, 11 are still eligible, 184 are active and 26 are rate-limited
- **THEN** the overview explains the 195 eligible accounts and the three blocked by sign-in
- **AND** one pending, eleven stopped and two missing records account for all fourteen sign-in requirements
