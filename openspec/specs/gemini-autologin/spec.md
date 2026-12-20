## Purpose

Define local Gemini credential sign-in, Google authorization-code extraction, encrypted onboarding, and provider-specific navigation.

## Requirements

### Requirement: The local autologin worker automates the Google sign-in

The Gemini autologin attempt SHALL run through the existing attempt worker,
reusing its ownership, cancellation, and single-active rule. The operator
SHALL supply the account's email/password once, and the login browser SHALL
perform the whole Google authorization without a hand-copied authorization
code. Two-factor steps follow their own requirements below.

#### Scenario: A complete sign-in lands the durable provider account

- **GIVEN** a claimed Gemini autologin record with stored credentials, a
  scripted Google sign-in, and an authorization code found on the manual
  redirect page
- **WHEN** the attempt completes
- **THEN** the durable access/refresh tokens are persisted through the
  existing encrypted onboarding path under the Google subject, the record's
  onboarding marker is done with the provider link, and the attempt is
  finished done

#### Scenario: Tokens and the code persist only through the encrypted path

- **GIVEN** an authorization code found in the browser and an exchange that
  returned tokens
- **WHEN** the outcome is recorded
- **THEN** the code and token values exist only as in-flight client
  arguments and encrypted provider-onboarding persistence, and no autologin
  state, log, marker, or summary carries them

#### Scenario: A cancelled attempt cancels the pending exchange

- **GIVEN** an attempt whose browser driver already submitted the found code
- **WHEN** the attempt task is cancelled before the exchange completes
- **THEN** the pending exchange is cancelled and awaited, and no onboarding
  write happens

#### Scenario: A late success is dropped

- **GIVEN** an exchange that settles after the attempt lost ownership
- **WHEN** the adapter observes the settled outcome
- **THEN** the summary never reaches the onboarding link and the attempt
  fails with the ownership conflict

### Requirement: The flow keeps the PKCE secrets in a bounded store

The sign-in service SHALL open one Google authorization flow whose published
authorization URL carries the client id, scopes, PKCE S256 challenge and
state, and SHALL keep the matching code verifier and state in a bounded
process-local store that never emits them. The flow SHALL expire lazily past
its budget, and terminal flows SHALL be retained only up to a small cap.

#### Scenario: The published URL carries no secret

- **GIVEN** a started attempt
- **WHEN** the attempt state is read during the sign-in
- **THEN** it carries the authorization URL and the flow expiry, and no
  verifier, state value, or token appears anywhere in the state

#### Scenario: A lost flow fails fast

- **GIVEN** an attempt whose flow id the process no longer knows (restart)
- **WHEN** the browser submits the found code
- **THEN** the attempt fails with a fixed safe message instead of starting
  another authorization

### Requirement: The authorization code is exchanged server-side and proved

The service SHALL exchange the found code exactly once with the flow's PKCE
verifier, SHALL refuse a token response without a refresh token, SHALL read
the account identity from the existing userinfo endpoint, and SHALL persist
only after both the exchange and the identity proof succeed. A failed
exchange, a missing refresh token, a failed identity proof, or a refused
onboarding SHALL turn the flow terminal with a fixed credential-safe message
and SHALL write nothing.

#### Scenario: A missing refresh token writes nothing

- **GIVEN** an exchange that returned an access token without a refresh
  token
- **WHEN** the completion is recorded
- **THEN** the flow turns terminal with a fixed safe message and no provider
  row is written

#### Scenario: An identity proof failure writes nothing

- **GIVEN** an exchange that succeeded but a userinfo call that failed
- **WHEN** the completion is recorded
- **THEN** the flow turns terminal with a fixed safe message and the store
  keeps no row for the attempt's identity

### Requirement: The driver automates the Google sign-in screens

The driver SHALL navigate to the attempt's authorization URL, sign in over
the email and password pages, answer an authenticator-app prompt from the
stored secret or the owner inbox, answer an email verification prompt from
the owner inbox, press the consent control, and extract the authorization
code on the manual redirect page through the narrow `/find` seam.
Recognition SHALL use stable form facts only.

#### Scenario: A complete sign-in reaches the code page

- **GIVEN** a claimed Gemini record whose account shows the standard email,
  password and consent pages
- **WHEN** the driver completes the authorization
- **THEN** the found code is handed to the flow adapter exactly once and the
  attempt completes with the persisted provider account

#### Scenario: A visible Google form remains actionable while busy

- **GIVEN** the confirmed identifier form with a visible input, `ready=complete`
  and Google's persistent `busy=true` indicator
- **WHEN** the driver evaluates the form
- **THEN** it fills the identifier instead of stalling on the busy indicator

#### Scenario: A secretless two-factor prompt asks the owner

- **GIVEN** a record without a stored TOTP secret facing an
  authenticator-app prompt
- **WHEN** the driver cannot answer it itself
- **THEN** the attempt requests the code through the existing owner inbox
  instead of guessing

#### Scenario: An email verification code comes from the owner inbox

- **GIVEN** a verification prompt whose code Google sent to the mailbox
- **WHEN** the driver cannot compute it
- **THEN** the attempt requests the code through the existing owner inbox
  and types the operator-supplied value once it arrives

### Requirement: The account chooser is answered only through explicit controls

On an account chooser the driver SHALL click only the tile of the record's
own email or the explicit "use another account" control, and SHALL otherwise
hold the attempt in owner help.

#### Scenario: An account tile is selected only when confirmed

- **GIVEN** an account chooser listing several accounts
- **WHEN** one tile carries the record's own email
- **THEN** that tile is clicked, and a chooser without a matching tile or
  explicit add-account control degrades to owner help instead of guessing

#### Scenario: An account tile is selected only when confirmed

- **GIVEN** an account chooser listing several accounts
- **WHEN** one tile carries the record's own email
- **THEN** that tile is clicked, and a chooser without a matching tile or
  explicit add-account control degrades to owner help instead of guessing

### Requirement: Wrong credentials stop the attempt without lockout retries

A rendered wrong-password error SHALL fail the attempt terminally with a
halt so automatic retries are refused, and the driver SHALL NOT retype the
password after that failure. Google's rendered unknown-account response SHALL
also fail permanently after its first response. A rejected authenticator code
after the one retry SHALL end the attempt the same way.

#### Scenario: One wrong password ends the attempt

- **GIVEN** stored credentials whose password Google rejects
- **WHEN** Google renders the wrong-password error
- **THEN** the attempt fails terminally with the password typed exactly once
  and the record is halted against automatic retries

#### Scenario: An unknown account stops after the first response

- **GIVEN** Google has rendered its unknown-account response for the submitted
  identifier
- **WHEN** the driver evaluates that response
- **THEN** the attempt fails permanently as `bad_email` without another
  identifier submission

### Requirement: Undecidable screens degrade to safe owner help

A screen the state machine cannot classify -- including CAPTCHA or phone
verification challenges -- SHALL hold the attempt in owner help with a fixed
message after a grace period, leaving the browser open. No state field, log
line, error message, or summary SHALL carry a password, a TOTP value, the
authorization code, the PKCE verifier, the state value, or any token; the
authorization URL is an operator-facing fact and the only published flow
value.

#### Scenario: An unknown page parks safely

- **GIVEN** the browser showing a page the classifier does not recognize
- **WHEN** the grace period passes
- **THEN** the attempt reports owner help with a fixed message and every
  captured state, log, and summary is free of credentials

#### Scenario: CAPTCHA stops automatic credential submission

- **GIVEN** a recognized human-verification challenge on the sign-in
- **WHEN** the driver processes the screen
- **THEN** it leaves the browser open for the owner and keeps the password
  submission count unchanged

### Requirement: Browser navigation changes block secret input

After focusing a field, the driver SHALL re-read the page and verify both a
Google host and a matching visible input before typing. It SHALL NOT use a
raw Return fallback when no submit control is available, and a credential or
code SHALL never be typed into a page on a foreign host.

#### Scenario: Focus lands on a foreign page

- **GIVEN** a form that changes to a non-Google page during focus
- **WHEN** the driver performs its post-focus check
- **THEN** the attempt fails safely and the credential is not typed

### Requirement: The /find seam stays narrow and credential-safe

The browser client SHALL expose the login-browser agent's `/find` endpoint
only as a fixed authorization-code finder that sends one repository-fixed
pattern, validates the returned match against the strict authorization-code
shape, refuses any other value, and never logs the match.

#### Scenario: An over-broad match is refused

- **GIVEN** a `/find` response whose match does not fit the strict
  authorization-code shape
- **WHEN** the driver asks for the code
- **THEN** the browser client raises a fixed browser error and the value is
  not returned to the caller

### Requirement: Reruns keep the subject-keyed onboarding and its duplicate protection

The service SHALL key the provider account by the Google subject read from
the userinfo endpoint and SHALL keep refusing a duplicate identity claimed
under a different account key. A rerun of the same autologin record that
signs in the same Google identity SHALL update the one subject-keyed row in
place, and the record's marker SHALL carry the linked account key.

#### Scenario: A rerun updates one row

- **GIVEN** a record that completed sign-in before with a given Google
  identity
- **WHEN** the operator runs the attempt again with the same identity
- **THEN** both flows complete under the same subject key and the provider
  store still holds exactly one row for it

#### Scenario: A subject claimed under another account key is refused

- **GIVEN** a provider row that already claims the subject under an
  operator-chosen account key
- **WHEN** a sign-in completes for the same subject
- **THEN** the flow turns terminal with a safe message and the store keeps
  exactly the pre-existing row

### Requirement: The provider seam keeps the existing autologin behavior intact

A ``gemini`` record SHALL require only email and password (TOTP secret
optional), and the import format MAY omit the secret for the providers
other than OpenAI. Records of the ``openai``
default, ``grok``, ``cursor``, and ``github_copilot`` providers SHALL keep their original
completeness rule, format, and behavior byte-for-byte, and the provider of
an existing record SHALL NOT be silently changed.

#### Scenario: A Gemini batch creates Gemini records

- **GIVEN** a Gemini import of ``email;password`` lines
- **WHEN** the import runs
- **THEN** each created record carries the ``gemini`` provider, its stored
  credentials omit the TOTP secret, and the records join the login queue

#### Scenario: Legacy records behave unchanged

- **GIVEN** records created before this change under ``openai``, ``grok``, ``cursor``,
  or ``github_copilot``
- **WHEN** completeness, claiming, importing, and marker views are evaluated
- **THEN** they answer exactly as before this change existed

### Requirement: The supervisor routes Gemini attempts by the record's provider

The supervisor SHALL run a ``gemini`` record with the Gemini worker and
widen the login browser's navigation to the proven Google hosts
(``accounts.google.com``, ``codeassist.google.com``) for that attempt only;
the token and userinfo endpoints SHALL stay server-side HTTP calls outside
the browser's allowlist.

#### Scenario: The supervisor routes by provider

- **GIVEN** a Gemini record, a Grok record, a Cursor record, a Copilot record, and an OpenAI record
- **WHEN** attempts start for each
- **THEN** the Gemini attempt runs the Gemini worker in a browser widened to
  the Google hosts, Grok keeps the xAI hosts, Cursor keeps its login hosts,
  Copilot keeps GitHub, and OpenAI keeps the default allowlist

### Requirement: The stored credential renews through the existing Google client

The stored Gemini credential SHALL be a durable refresh-token grant whose
renewal is the existing `refresh_google_tokens` grant of the unchanged
Google client. This change SHALL persist the refresh token but SHALL NOT
wire renewal into serving: a later serving change owns that wiring and maps
an upstream refusal to `reauth_required`.

#### Scenario: The refresh path stays unwired and typed

- **GIVEN** a stored Gemini credential with its refresh token
- **WHEN** the serving-side refresh wiring is designed later
- **THEN** it renews through the existing client's refresh grant and maps an
  upstream refusal to re-authentication
