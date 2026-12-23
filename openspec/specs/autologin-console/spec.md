## Purpose

Define how the autologin dashboard explains active work, queue order and the next action for large account batches.

## Requirements

### Requirement: The queue overview names who is signing in and who must act

The autologin dashboard page SHALL render a queue overview that names the account currently signing in with its number, email or label, and its queue position. When no account is signing in, the overview SHALL name the first queued account with its queue position. The overview SHALL expose filter chips with live counts for running, queued, needs action, errors, completed, and all, and selecting a chip SHALL limit the account list to accounts in that category.

An account's primary category SHALL be resolved in priority order: running (active browser window or an in-flight sign-in state), needs action (phone, SMS code, owner help, operator wait, or parked), errors (failed, halted, rate-limited, or carrying an error), queued (holding a queue position), completed (signed in). Each account SHALL belong to exactly one primary category.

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

### Requirement: Every account row shows its position, stop reason and next action

Each account row in the autologin dashboard list SHALL show its queue position when queued, its stop reason when stopped with an error text, a halted flag, or failed attempts, and exactly one primary action matching its state: open the browser screen while running, enter a phone number or SMS code when requested, open the account when operator help or review is needed, resume when parked, or retry the sign-in after a failure. Row actions SHALL use the existing autologin API endpoints.

#### Scenario: Failed account offers retry

- **WHEN** an account is failed or halted without an active window and carries an error
- **THEN** the row shows the error text and a retry action that posts to the existing retry endpoint

#### Scenario: Waiting accounts open their input controls

- **WHEN** an account waits for a phone number, an SMS code, operator help, or the owner
- **THEN** the row offers the matching open or input action and no destructive default

#### Scenario: Queued accounts show their position

- **WHEN** an account holds a queue position
- **THEN** the row shows "position X of Y" without a launch action
