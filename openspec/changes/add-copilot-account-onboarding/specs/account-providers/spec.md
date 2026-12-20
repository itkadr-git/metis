## MODIFIED Requirements

### Requirement: The dashboard renders provider accounts on the accounts page

The accounts page SHALL show provider accounts with identity, lifecycle,
timestamps and a provider filter. Dashboard admins MAY read it; add and
delete SHALL require write access. Credential inputs SHALL be write-only and
cleared after success and close. Cursor SHALL use its dedicated onboarding
route; GitHub Copilot SHALL use the device-flow branch without token inputs.
Deletion SHALL require confirmation. The section SHALL NOT expose credentials
or add OAuth, routing or lifecycle controls.

#### Scenario: Stored facts and provider filter render

- **WHEN** an administrator opens the section and selects one provider
- **THEN** rows show identity, lifecycle and timestamps and only the selected provider remains

#### Scenario: Successful onboarding clears credentials

- **WHEN** an account is added successfully through the generic token form
- **THEN** the dialog closes and every token input is cleared without rendering a token value

#### Scenario: The Cursor path collects only the account key and the user API key

- **GIVEN** an operator with write access who selects Cursor in the add form
- **WHEN** the form renders
- **THEN** only the account key and a write-only Cursor user API key input are offered, and no access, refresh, or ID token input is rendered

#### Scenario: The Cursor path submits to the Cursor onboarding route only

- **GIVEN** a completed Cursor add form
- **WHEN** the operator submits
- **THEN** the request carries only the account key and the API key to `POST /api/provider-accounts/cursor/onboard`, and the generic onboarding route is not called

#### Scenario: A failed Cursor onboarding keeps the form open without echoing the API key

- **WHEN** the Cursor onboarding route refuses with a safe error envelope
- **THEN** the dialog stays open, shows the safe message, keeps the masked API key for a corrected retry, and renders no API-key value as text

#### Scenario: The Cursor success shows the safe usage summary and clears the API key

- **WHEN** a Cursor onboarding succeeds
- **THEN** the dialog renders the numeric-safe usage summary (billing-cycle bounds, included and remaining amounts, total percent, enabled flag) without upstream text, and closing it leaves no API-key value in the form

#### Scenario: The Copilot branch collects the account key without token inputs

- **GIVEN** an operator with write access who selects GitHub Copilot in the add form
- **WHEN** the form renders
- **THEN** only the account key is offered and no access, refresh, or ID token input is rendered

#### Scenario: Deletion requires confirmation

- **WHEN** an operator chooses delete
- **THEN** a confirmation naming provider and account key precedes the request

#### Scenario: Read-only access disables mutations

- **WHEN** a principal lacks write access
- **THEN** add and delete controls are disabled

## ADDED Requirements

### Requirement: Accounts UI drives the Copilot device flow safely

The add form SHALL run the GitHub Copilot device flow under the operator's
account key. It SHALL start only on the explicit start action, follow server
poll intervals including `slow_down`, keep transport refusals pending, and
finish success with the account result and session metadata. Closing,
provider switch, or unmount SHALL cancel timers and drop late answers. Flow
ids, device codes, and token values SHALL NOT be rendered.

#### Scenario: Pending, slow down, and success render in one flow

- **WHEN** the provider answers pending, then `slow_down`, then success
- **THEN** the UI follows the updated intervals, shows the account result with the session expiry and refresh metadata, refreshes the account list, and never renders the flow id or a token

#### Scenario: A transport refusal keeps the flow retryable

- **GIVEN** a poll answered pending with the fixed safe transport message
- **WHEN** the operator waits
- **THEN** the flow stays pending with the safe note shown and keeps polling until it succeeds or turns terminal

#### Scenario: Terminal outcomes are safe and restartable

- **WHEN** the flow turns expired, denied, or error
- **THEN** the UI shows the fixed safe message, schedules no further polls, and can start a fresh flow under the same account key

#### Scenario: Closing, switching, or unmounting cancels the flow

- **GIVEN** a pending flow when the dialog closes, the provider changes, or the section unmounts
- **WHEN** a late poll answer arrives afterwards
- **THEN** no further poll is scheduled, the answer produces no toast or state update, and reopening offers the intro again

#### Scenario: The start action needs a non-blank account key

- **GIVEN** the Copilot branch with an empty account key
- **WHEN** the operator looks at the start action
- **THEN** the action stays disabled, and a refused start shows the safe envelope message without leaving flow state behind
