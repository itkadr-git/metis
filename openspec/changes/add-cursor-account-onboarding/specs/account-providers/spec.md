## ADDED Requirements

### Requirement: Cursor onboarding exchanges once and persists behind a usage proof

`POST /api/provider-accounts/cursor/onboard` SHALL require admin+write access.
It SHALL exchange the Cursor user API key once, fetch usage once as proof and
persist only after both succeed. The stored record SHALL use the operator's
account key and carry neither refresh token nor identity subject.

#### Scenario: A successful onboarding lands one profile-optional record with its usage proof

- **GIVEN** a dashboard principal with admin and write access, a Cursor
  user API key, and an account key with no stored record
- **WHEN** the route is called
- **THEN** the API key is exchanged exactly once, the usage endpoint is
  fetched exactly once with the exchanged access token, and exactly one
  `active` store record exists for the pair with no refresh credential and
  no identity subject

#### Scenario: A failed exchange or proof answers safely and writes nothing

- **GIVEN** an API key exchange or a usage fetch that fails
- **WHEN** the route is answered
- **THEN** the envelope carries the client's fixed credential-safe message
  and allowlisted code, the store is unchanged, and no provider-account
  audit event is written

#### Scenario: Blank inputs are refused before any upstream call

- **GIVEN** an onboarding request with a blank API key or a blank account
  key
- **WHEN** the request is answered
- **THEN** the generic `validation_error` envelope is returned, no upstream
  call runs, nothing is written, and no provider-account audit event is
  recorded

### Requirement: The Cursor account key stays operator-supplied

The Cursor onboarding SHALL use exactly the stable opaque account key the
operator supplied. The account key SHALL NOT be derived from the API key,
the access token, or the usage data, and the workflow SHALL NOT invent an
identity subject.

#### Scenario: The stored identity is the operator-supplied pair

- **GIVEN** an onboarding request carrying an account key
- **WHEN** the workflow persists the account
- **THEN** the stored account key equals the operator-supplied value
  exactly and no identity subject is recorded

#### Scenario: Reimporting the same key updates one record

- **GIVEN** a stored record onboarded earlier under an account key
- **WHEN** the same account key is onboarded again with a fresh exchange
- **THEN** the store still holds exactly one record for the pair, and the
  answer reports that no record was created together with the previous
  lifecycle state

### Requirement: The Cursor onboarding response renders numeric-safe usage only

The Cursor onboarding response SHALL carry the stored record's view, the
created flag, the previous lifecycle state, and a usage view limited to
billing-cycle bounds, plan usage amounts and percents, spend-limit amounts,
and the enabled flag. Upstream response text and any raw upstream payload
SHALL have no field on the response schemas.

#### Scenario: The usage view carries declared numeric facts only

- **GIVEN** an onboarding whose usage snapshot carries upstream text
  fields
- **WHEN** the response is rendered
- **THEN** the usage view reports the cycle bounds, plan and spend-limit
  numbers, and the enabled flag, and no upstream text appears in the body

### Requirement: The Cursor onboarding surface carries no credential material

No Cursor onboarding response, error envelope, validation failure, log
line, or audit detail SHALL carry the API key, any token value, stored
ciphertext, or upstream response text.

#### Scenario: Responses, logs, and audit stay credential-free

- **GIVEN** onboardings that succeed and that are refused
- **WHEN** the response bodies, captured application log lines, and audit
  rows are inspected
- **THEN** no API-key or token value and no upstream text appears on any of
  these surfaces

### Requirement: Cursor onboarding is access-gated and audited

Each completed Cursor onboarding SHALL write one
`cursor_provider_account_onboarded` audit event carrying the dashboard
actor, the provider/account-key target, and identity/lifecycle details
only. A request refused before a mutation SHALL write no provider-account
audit event.

#### Scenario: Refused requests leave no audit event

- **GIVEN** a principal without dashboard admin or write access
- **WHEN** the route is called
- **THEN** the answer is the permission envelope (403), no upstream call
  runs, nothing is written, and no provider-account audit event is recorded

#### Scenario: Completed onboardings are audited

- **GIVEN** a dashboard principal with admin and write access
- **WHEN** an onboarding completes
- **THEN** one audit event is recorded with the pair as target and the
  provider, account key, created flag, and previous state as details

## MODIFIED Requirements

### Requirement: The dashboard renders provider accounts on the accounts page

The accounts page SHALL show provider accounts with identity, lifecycle,
timestamps and a provider filter. Dashboard admins MAY read it; add/delete
SHALL require write access. Credential inputs SHALL be write-only and cleared
after success and close. Cursor SHALL use its dedicated onboarding route and
safe usage summary. Deletion SHALL require confirmation. The section SHALL NOT
expose credentials or add OAuth, routing or lifecycle controls.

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

#### Scenario: Deletion requires confirmation

- **WHEN** an operator chooses delete
- **THEN** a confirmation naming provider and account key precedes the request

#### Scenario: Read-only access disables mutations

- **WHEN** a principal lacks write access
- **THEN** add and delete controls are disabled
