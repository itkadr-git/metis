## ADDED Requirements

### Requirement: The local autologin worker automates the Copilot device sign-in

The Copilot autologin attempt SHALL run through the existing attempt worker,
reusing its ownership, cancellation, and single-active rule, with the
device-flow adapter, the GitHub sign-in driver, and the onboarding link as
its callbacks. The operator SHALL supply the account's email/password once;
the login browser SHALL perform the whole device authorization without a
manual code transfer.

#### Scenario: A complete sign-in lands the provider account

- **GIVEN** a claimed Copilot autologin record with stored credentials and a
  scripted GitHub sign-in
- **WHEN** the attempt completes
- **THEN** the durable GitHub token is persisted through the existing
  proof-gated onboarding path, the record's onboarding marker is done with
  the provider link, and the attempt is finished done

#### Scenario: A cancelled attempt cancels the pending poll

- **GIVEN** an attempt whose browser driver is still running
- **WHEN** the attempt task is cancelled
- **THEN** the pending device-flow poll is cancelled and awaited, and no
  onboarding write happens

### Requirement: The GitHub driver automates the sign-in screens

The driver SHALL navigate to the GitHub device page, sign in over the
combined identifier/password form (or the split identifier and password
forms), enter the device user code, press the authorize consent, and stop at
the connected confirmation. A profile already signed in to GitHub SHALL
reach the code entry without typing credentials. The device code and the
verification URL SHALL be published to the attempt state for the operator
view.

#### Scenario: An already-signed-in profile skips the login form

- **GIVEN** a browser profile with a GitHub session
- **WHEN** the driver reaches the device page
- **THEN** the user code is entered and the consent confirmed without any
  credential typing

#### Scenario: The operator sees the verification facts

- **GIVEN** a started attempt
- **WHEN** the attempt state is read during the sign-in
- **THEN** it carries the GitHub device verification URL and the user code

#### Scenario: Browser chrome does not capture credential typing

- **GIVEN** Chromium's address bar has operating-system focus
- **WHEN** the driver fills a GitHub form field
- **THEN** the browser agent scrolls the field into view and clicks it through
  CDP before sending keyboard input

### Requirement: Wrong GitHub credentials stop the attempt without lockout retries

A rendered wrong-password (or rejected identifier) error SHALL fail the
attempt terminally with a halt so automatic retries are refused, and the
driver SHALL NOT retype the password after that failure.

#### Scenario: One wrong password ends the attempt

- **GIVEN** stored credentials whose password GitHub rejects
- **WHEN** GitHub renders the wrong-password error
- **THEN** the attempt fails terminally with the password typed exactly once
  and the record is halted against automatic retries

### Requirement: Two-factor codes come from the stored secret or the owner inbox

The driver SHALL answer an authenticator-app prompt from the record's stored
TOTP secret with fresh-window timing and at most one retry before a
terminal failure. When no secret is stored, or GitHub asks for an SMS code,
the driver SHALL request the code through the existing owner SMS-code inbox
and type the supplied value. An undecidable two-factor screen SHALL be safe
owner help.

#### Scenario: A secretless record asks the owner

- **GIVEN** a Copilot record without a stored TOTP secret facing a two-factor
  prompt
- **WHEN** the driver cannot answer it itself
- **THEN** the attempt reports the SMS-code request through the existing
  inbox state and types the operator-supplied code when it arrives

#### Scenario: A rejected code is not guessed twice

- **GIVEN** a two-factor prompt whose stored-secret code GitHub rejects
- **WHEN** the retry with a fresh window is also rejected
- **THEN** the attempt fails terminally and no further codes are typed

### Requirement: Undecidable screens degrade to safe owner help

A screen the state machine cannot classify SHALL hold the attempt in owner
help with a fixed message after a grace period, leaving the browser open.
No state field, log line, error message, or summary SHALL carry a password,
a TOTP value, the device code, or any token; the verification URL and user
code are operator-facing facts and are the only published flow values.

#### Scenario: An unknown page parks safely

- **GIVEN** the browser showing a page the classifier does not recognize
- **WHEN** the grace period passes
- **THEN** the attempt reports owner help with a fixed message and every
  captured state, log, and summary is free of credentials

### Requirement: Success persists only the durable GitHub token under the record's stable key

A completed sign-in SHALL persist only the durable GitHub token (no refresh
credential, no identity subject), keyed by the stable key derived from the
autologin record number alone. The key SHALL NOT be derived from the device
code, the token, or session metadata, so every rerun updates the record's one
provider row idempotently. The Copilot session token SHALL stay proof-only
inside the existing service and SHALL never be stored, returned, or logged by
the worker path.

#### Scenario: A failed proof writes nothing

- **GIVEN** a token poll that succeeded and a Copilot session exchange that
  failed
- **WHEN** the attempt settles
- **THEN** the provider store holds no new row, the marker stays pending,
  and the attempt fails with the service's fixed safe message

#### Scenario: A rerun updates one record

- **GIVEN** a record that completed sign-in before
- **WHEN** the operator starts the attempt again
- **THEN** both device authorizations run under the same account key and the
  store still holds exactly one row for the pair

### Requirement: The existing autologin console imports provider-specific records

The batch-import request and UI SHALL offer ``openai`` by default and
``github_copilot`` explicitly. Copilot SHALL accept email/password with an
optional TOTP secret. An import SHALL reject an existing email under another
provider before mutating any record.

#### Scenario: An operator imports Copilot credentials once

- **GIVEN** the existing batch-import form with GitHub Copilot selected
- **WHEN** the operator submits email/password credentials
- **THEN** a Copilot record is created and queued for automatic sign-in

#### Scenario: An email cannot change provider implicitly

- **GIVEN** an existing OpenAI autologin record
- **WHEN** the same email is submitted as a Copilot import
- **THEN** the import reports a conflict and neither the record provider nor
  its credentials are changed

### Requirement: The supervisor runs the record's provider flow

The supervisor SHALL select the worker and navigation allowlist from the
persisted provider. A Copilot attempt SHALL allow only GitHub navigation in
both the client and the login-browser container.

#### Scenario: A queued Copilot record starts automatically

- **GIVEN** a queued Copilot record with stored credentials
- **WHEN** the supervisor claims its attempt
- **THEN** it launches the GitHub-restricted browser and performs device
  authorization without manual code transfer

### Requirement: The provider seam keeps the existing autologin behavior intact

The store's provider field SHALL be optional with the ``openai`` default:
records created without a provider, and their onboarding markers, SHALL keep
the original completeness rule (email, password, and TOTP secret required)
and the original marker shape. The browser navigation allowlist SHALL
default to the current OpenAI sign-in pair, widened only for an attempt that
explicitly passes other hosts.

#### Scenario: Legacy records behave unchanged

- **GIVEN** a record created before the provider seam, with no provider key
- **WHEN** completeness, claiming, and marker views are evaluated
- **THEN** they answer exactly as before the seam existed
