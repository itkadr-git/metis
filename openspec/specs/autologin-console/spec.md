## Purpose

Define how the autologin dashboard explains active work, queue order and the next action for large account batches.

## Requirements

### Requirement: The console exposes the dedicated Cursor connection method

An authorized operator SHALL be able to select Cursor from the automatic sign-in console. The console SHALL identify personal-key import explicitly and open the same dedicated import as the provider accounts section. It SHALL NOT send Cursor credentials to the batch endpoint or enqueue any password login for Cursor.

#### Scenario: An operator chooses Cursor

- **WHEN** the operator selects Cursor in the sign-in console
- **THEN** the personal-key connection is available without a local ID, password batch, TOTP or SMS inputs
- **AND** submitting the key uses the dedicated Cursor onboarding API and leaves the password queue untouched
- **AND** the Cursor view hides other providers' queue, browser controls and SMS settings until the operator changes the service back

#### Scenario: A provider switch drops sensitive form state

- **WHEN** the operator leaves the Cursor method for a different provider
- **THEN** no Cursor key is available in the batch form and no batch is automatically submitted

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

### Requirement: Pool health counters distinguish reauthentication from stopped attempts

The autologin queue overview SHALL separately display the number of pool accounts in `reauth_required`, the number of accounts whose automatic attempt is halted at `email_code`, and the total number of accounts whose automatic attempt is halted. These counters SHALL be derived from the corresponding pool-account and automatic-attempt fields and SHALL remain separate from the mutually exclusive running, queued, needs-action, errors and completed categories.

#### Scenario: Reauthentication and halted attempts are counted independently

- **WHEN** one pool account requires reauthentication and is halted at `email_code`, while another active pool account is halted after a browser failure
- **THEN** the overview reports one reauthentication, one halted email-code attempt and two halted attempts in total
- **AND** these values do not change the queue-category counts

#### Scenario: A working account is not reported as requiring reauthentication

- **WHEN** an active pool account has no halted automatic attempt and is not in `reauth_required`
- **THEN** it does not increment any pool-health counter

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

### Requirement: Cursor sign-in offers direct browser approval

Both Cursor connection entry points SHALL offer browser approval without requiring a typed key, password or local ID. The operator SHALL see that a personal key is created in Cursor, how to revoke it and whose plan is used. Manual key import SHALL remain a separate explicit choice. Only a validated HTTPS Cursor login destination MAY open, with no referrer or opener access.

#### Scenario: Owner confirms in the browser

- **WHEN** an operator chooses browser login from either Cursor form
- **THEN** the form displays the confirmation link, pending state and cancellation option, polls at the server interval, and refreshes the account list and shows the verified result on success
- **AND** the UI never asks for a vendor password or writes the flow to browser storage

#### Scenario: Invalid approval links never begin polling

- **WHEN** a start response contains an invalid challenge, malformed UUID, control character, unexpected parameter or untrusted destination
- **THEN** the UI rejects the link before displaying it or polling, cancels the attempt and offers a retry

#### Scenario: Switch, close or decline

- **WHEN** the operator changes the method or service, closes the form, or cancels an attempt
- **THEN** timers stop, pending attempts are cancelled and late start or poll results cannot restore a link or report success

#### Scenario: The flow expires or cannot start

- **WHEN** the server reports a missing flow, SDK unavailability or an upstream failure
- **THEN** safe localized feedback and an explicit retry or personal-key alternative are available

### Requirement: Operators decide each email-code recovery

The console SHALL present current email challenges for uniquely matched Codex accounts needing reauthentication as a separate group. It SHALL offer account-bound reauthentication through the provider's own page and confirmation before manual pool removal. Grouping SHALL NOT change account status, issue another sign-in, or collect email codes in Metis. An ambiguous identity SHALL NOT receive a targeted action.

#### Scenario: The Accounts detail is covered by the sign-in console

- **WHEN** an operator opens automatic sign-in, including a direct link to email recovery
- **THEN** the hidden Accounts detail SHALL NOT initiate a live reset-credit lookup while the console or its recovery dialogs are open
- **AND** closing automatic sign-in restores normal credit lookup for the selected account

#### Scenario: An operator chooses a single recovery

- **WHEN** the operator selects an account in the email-code group and requests verification
- **THEN** the existing OAuth dialog targets that account and the operator can complete verification with the provider
- **AND** after successful reauthentication the account leaves the group

#### Scenario: A previous challenge belongs to a working account

- **WHEN** a stale email challenge belongs to an active or rate-limited pool account
- **THEN** it stays out of current email recovery and the console retains its history

#### Scenario: An email challenge is still open

- **WHEN** an operator selects a record with an open browser waiting for email verification
- **THEN** the group offers to end the wait, keeping new authorization and removal unavailable until the browser has closed

#### Scenario: The operator declines removal

- **WHEN** the operator cancels confirmation for a single pool account
- **THEN** no deletion request is sent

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

### Requirement: Sign-in outcomes distinguish previous attempts from current recovery

Each stopped row and its detail SHALL show the same localized result from available steps, retries and diagnostics, explicitly noting an unsaved reason. Only a unique local link SHALL supply `poolStatus`. The console SHALL discard external status and `stopReason` claims, distinguish previous failures on active or limited accounts and offer a current recovery filter separate from queue categories.

#### Scenario: A stopped entry lacks an error string

- **WHEN** a parked entry has `email_code` and another halted entry has no saved step, failures or error
- **THEN** the first explains that verification by email is required and the second explains that retries stopped without a saved reason
- **AND** neither result is reported as successful based on a previous onboarding marker

#### Scenario: Historical and current rows share a step

- **WHEN** an active and a reauthentication-required account both have a past provider rejection
- **THEN** only the latter is offered in the current recovery filter and the active account's previous result remains readable

### Requirement: Email recovery supports reviewed multi-selection

A writer with access to the console SHALL be able to select multiple uniquely linked, inactive email-code recoveries and review them using the history-preserving pool removal dialog. A live attempt, a changed link, a recovered account or an ambiguous identity SHALL NOT be an eligible email group target.

#### Scenario: A selected wait becomes live

- **WHEN** an attempt becomes live while the removal list is being reviewed
- **THEN** the UI prevents deletion for that wait, even if its browser window is unavailable
- **AND** individual provider verification remains available for other eligible entries
