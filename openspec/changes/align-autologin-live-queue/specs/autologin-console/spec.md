## MODIFIED Requirements

### Requirement: The queue overview names who is signing in and who must act

The overview SHALL identify the active account by number, email or label and queue position, or name the first queued account and its position when idle. Live filters SHALL assign each record to exactly one category in priority order: running, needs action, errors, queued, completed or idle. The all-record filter SHALL include every category.

#### Scenario: Active sign-in is named

- **WHEN** an account has an open browser window or an in-flight sign-in state
- **THEN** the overview names that account with its email or label and its queue position
- **AND** the "running" chip counts it and the filtered list shows only running accounts

#### Scenario: Nothing is signing in

- **WHEN** no account is running but the queue holds accounts
- **THEN** the overview names the first queued account with its position

#### Scenario: Filter chips partition the list

- **WHEN** the operator selects a filter chip
- **THEN** the list shows only accounts whose primary category matches the chip
- **AND** the "all" chip restores the full list

#### Scenario: Several states apply to a record without a live attempt

- **WHEN** the queue reports overlapping flags
- **THEN** phone, SMS, help, owner waits and parked records take priority over failed, halted, rate-limited or error-carrying records
- **AND** both categories take priority over a queue position, which takes priority over a completed sign-in

## ADDED Requirements

### Requirement: Live attempts are distinct from controllable windows

The local sign-in list SHALL report `auto.attemptActive` from the same attempt lease as the overview, independently of `auto.window`. A live attempt SHALL take priority over alert categories. The console SHALL request and display a browser screen only for a selected row with a controllable window. Older responses without the new field SHALL retain window and in-flight state detection.

#### Scenario: An email wait is active without a controllable screen

- **WHEN** a local email challenge is live and its browser is unavailable
- **THEN** the console counts the row as running and offers to stop the wait
- **AND** the email group withholds verification and removal, and the detail card withholds retry and deletion

#### Scenario: A window disappears

- **WHEN** a refreshed listing reports that the selected browser window has closed
- **THEN** the console hides the previous image and its click target
- **AND** an inactive parked email challenge remains in the manual group if the account still needs reauthentication

### Requirement: Queue details and totals agree with the visible records

The queue filters SHALL include an idle category for otherwise unclassified rows. The category counts SHALL sum to the all-record count. The local summary SHALL distinguish current pool email waits, the halted subset and the halted total across all records. The detail card SHALL stay within the selected filter and show no account controls for an empty result.

#### Scenario: A large queue includes idle records

- **WHEN** 224 records include one live wait, 52 requests for action, 15 errors, 154 completed and two idle rows
- **THEN** each of the 224 rows appears under exactly one category, including both idle rows under the idle filter

#### Scenario: The operator returns during a different attempt

- **WHEN** a previous selection is stored and the operator opens the console during another sign-in
- **THEN** the detail card defaults to the current attempt, or the first queued record when there is no active attempt
- **AND** an explicit selection in the current view takes precedence while that row remains visible

#### Scenario: A blocked queue entry has an earlier position

- **WHEN** the earliest stored queue position belongs to a stopped record and a later entry is classified as queued
- **THEN** the next queued account and the default queued detail identify the earliest record in the queued category
