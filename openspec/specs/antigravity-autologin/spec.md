## Purpose

Define local Antigravity credential sign-in, pinned OAuth callback extraction and encrypted onboarding.

## Requirements

### Requirement: The local autologin worker automates the Antigravity sign-in

The Antigravity autologin attempt SHALL run through the existing attempt
worker, reusing its ownership, cancellation, and single-active rule. The
operator SHALL supply the account's Google email/password once, and the login
browser SHALL perform the whole Google authorization for the Antigravity
client identity without a hand-copied authorization code. Two-factor steps
follow their own requirements below.

#### Scenario: A complete sign-in lands the durable provider account

- **GIVEN** a claimed Antigravity autologin record with stored credentials, a
  scripted Google sign-in, and a loopback callback carrying a code and the
  flow's state
- **WHEN** the attempt completes
- **THEN** the durable access/refresh tokens are persisted through the
  existing encrypted onboarding path under the Google subject with the
  ``antigravity`` provider key, the record's onboarding marker is done with
  the provider link, and the attempt is finished done

#### Scenario: Tokens and the callback stay out of every surface

- **GIVEN** a callback read in the browser and an exchange that returned
  tokens
- **WHEN** the outcome is recorded
- **THEN** the code, the state value, and the token values exist only as
  in-flight client arguments and encrypted provider-onboarding persistence,
  and no autologin state, log, marker, or summary carries them

#### Scenario: A cancelled attempt cancels the pending exchange

- **GIVEN** an attempt whose browser driver already submitted the found
  callback pair
- **WHEN** the attempt task is cancelled before the exchange completes
- **THEN** the pending exchange is cancelled and awaited, and no onboarding
  write happens

#### Scenario: A late success is dropped

- **GIVEN** an exchange that settles after the attempt lost ownership
- **WHEN** the adapter observes the settled outcome
- **THEN** the summary never reaches the onboarding link and the attempt
  fails with the ownership conflict

### Requirement: The callback is read without a host server through one narrow finder

The sign-in SHALL NOT bind a local port or run a host-side script. The login
browser's agent SHALL expose navigation-history URLs through a narrow finder.
Metis SHALL send one repository-fixed callback pattern and refuse any match
that does not parse back into exactly the Antigravity callback with one
strictly shaped authorization code and one strictly shaped state.

#### Scenario: A malformed or foreign callback is refused at the seam

- **GIVEN** a `/find_history` match for a different host, port, path, or one without
  a strictly shaped code and state
- **WHEN** the finder reads the page
- **THEN** it raises a fixed browser error that retries until the flow's
  grace period, and no value reaches the adapter

#### Scenario: No callback server exists on the host

- **GIVEN** the consent step completes and Google redirects the browser to
  the loopback callback
- **WHEN** the sign-in continues
- **THEN** no local port was bound and no host-side script was run

#### Scenario: Chromium replaces the failed callback with an error page

- **GIVEN** the attempted loopback callback ends at `chrome-error://`
- **WHEN** the finder reads Chromium's navigation history
- **THEN** the original callback URL is recovered with its code and state even
  though the visible page has neither

### Requirement: The callback state is verified strictly before the exchange

The service SHALL compare the handed state with the flow's own state value
under the flow lock before any exchange, and a mismatch SHALL turn the flow
terminal with a fixed credential-safe message and SHALL write nothing.

#### Scenario: A wrong or foreign state writes nothing

- **GIVEN** a callback whose state does not equal the started flow's state
  (another flow, another provider, or a tampered redirect)
- **WHEN** the driver hands the pair over and the completion runs
- **THEN** the flow turns terminal with a fixed safe message, no exchange is
  attempted, and the provider store keeps no new row

### Requirement: The authorization code is exchanged through the Antigravity client identity

The service SHALL exchange the found code exactly once with the flow's PKCE
verifier through the existing Antigravity client -- its own client id,
secret, scopes and loopback redirect, never the Gemini CLI pair.

#### Scenario: The exchange carries the Antigravity client identity

- **GIVEN** a found callback pair whose state matched the flow
- **WHEN** the exchange runs
- **THEN** it posts the Antigravity client id, secret, scope set and loopback
  redirect with the flow's PKCE verifier, and the Gemini client identity is
  never used

### Requirement: The completion is proved and atomic

The service SHALL refuse a token response without a refresh token, SHALL read
the account identity from the existing Google userinfo endpoint, and SHALL
persist only after both the exchange and the identity proof succeed. A failed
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

### Requirement: The driver automates the Google sign-in screens and reads the loopback completion

The driver SHALL reuse the Google screen machine to navigate to the attempt's
authorization URL, sign in over the email and password pages, answer an
authenticator-app prompt from the stored secret or the owner inbox, answer an
email verification prompt from the owner inbox, press the consent control,
and read the loopback callback on the completion screen through the narrow
finder. Recognition SHALL use stable form facts only.

#### Scenario: A complete sign-in reaches the loopback callback

- **GIVEN** a claimed Antigravity record whose account shows the standard
  email, password and consent pages followed by the loopback redirect
- **WHEN** the driver completes the authorization
- **THEN** the callback pair is handed to the flow adapter exactly once and
  the attempt completes with the persisted provider account

#### Scenario: A secretless two-factor prompt asks the owner

- **GIVEN** a record without a stored TOTP secret facing an
  authenticator-app prompt
- **WHEN** the driver cannot answer it itself
- **THEN** the attempt requests the code through the existing owner inbox
  instead of guessing

#### Scenario: A callback page value that never arrives degrades to owner help

- **GIVEN** the browser sitting on the attempted loopback callback without a
  readable pair
- **WHEN** the flow's completion grace passes
- **THEN** the attempt reports owner help instead of retrying forever

### Requirement: Wrong credentials stop the attempt without lockout retries

A rendered wrong-password error SHALL fail the attempt terminally with a
halt so automatic retries are refused, and the driver SHALL NOT retype the
password after that failure. A rejected authenticator code after the one
retry SHALL end the attempt the same way.

#### Scenario: One wrong password ends the attempt

- **GIVEN** stored credentials whose password Google rejects
- **WHEN** Google renders the wrong-password error
- **THEN** the attempt fails terminally with the password typed exactly once
  and the record is halted against automatic retries

### Requirement: Undecidable screens degrade to safe owner help

A screen the state machine cannot classify -- including CAPTCHA or phone
verification challenges -- SHALL hold the attempt in owner help with a fixed
message after a grace period, leaving the browser open. No state field, log
line, error message, or summary SHALL carry a password, a TOTP value, the
authorization code, the state value, the PKCE verifier, or any token; the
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

### Requirement: The account is keyed by the Google subject under the antigravity provider

The service SHALL key the provider account by the Google subject read from
the userinfo endpoint under the ``antigravity`` provider key. A rerun of the
same autologin record that signs in the same Google identity SHALL update the
one subject-keyed row in place, and the record's marker SHALL carry the
linked account key.

#### Scenario: A rerun updates one row

- **GIVEN** a record that completed sign-in before with a given Google
  identity
- **WHEN** the operator runs the attempt again with the same identity
- **THEN** both flows complete under the same subject key and the provider
  store still holds exactly one ``antigravity`` row for it

#### Scenario: A subject claimed under another account key is refused

- **GIVEN** an ``antigravity`` row that already claims the subject under an
  operator-chosen account key
- **WHEN** a sign-in completes for the same subject
- **THEN** the flow turns terminal with a safe message and the store keeps
  exactly the pre-existing row

#### Scenario: The same Google subject stays independent per provider

- **GIVEN** a stored Gemini row for a Google subject
- **WHEN** an Antigravity sign-in completes for the same subject
- **THEN** the store keeps the Gemini row untouched and lands its own
  ``antigravity`` row

### Requirement: Duplicate identity protection stays strict per provider

The service SHALL refuse a Google subject an ``antigravity`` row already
claims under a different account key.

#### Scenario: A subject claimed under another account key is refused

- **GIVEN** an ``antigravity`` row that already claims the subject under an
  operator-chosen account key
- **WHEN** a sign-in completes for the same subject
- **THEN** the flow turns terminal with a safe message and the store keeps
  exactly the pre-existing row

### Requirement: The provider seam keeps the existing autologin behavior intact

An ``antigravity`` record SHALL require only email and password (TOTP secret
optional), and the import format MAY omit the secret for the providers
other than OpenAI. Records of the ``openai``
default, ``grok``, ``cursor``, ``gemini``, and ``github_copilot`` providers SHALL keep their
original completeness rule, format, and behavior byte-for-byte, and the
provider of an existing record SHALL NOT be silently changed.

#### Scenario: An Antigravity batch creates Antigravity records

- **GIVEN** an Antigravity import of ``email;password`` lines
- **WHEN** the import runs
- **THEN** each created record carries the ``antigravity`` provider, its
  stored credentials omit the TOTP secret, and the records join the login
  queue

#### Scenario: Legacy records behave unchanged

- **GIVEN** records created before this change under ``openai``, ``grok``,
  ``cursor``, ``gemini``, or ``github_copilot``
- **WHEN** completeness, claiming, importing, and marker views are evaluated
- **THEN** they answer exactly as before this change existed

### Requirement: The supervisor routes Antigravity attempts by the record's provider

The supervisor SHALL run an ``antigravity`` record with the Antigravity
worker and widen the login browser's navigation to exactly the host the
driver itself navigates (``accounts.google.com``) for that attempt only; the
loopback callback SHALL be reached by the provider's own redirect, and the
token, userinfo and Cloud Code endpoints SHALL stay server-side HTTP calls
outside the browser's allowlist.

#### Scenario: The supervisor routes by provider

- **GIVEN** an Antigravity record, a Gemini record, and an OpenAI record
- **WHEN** attempts start for each
- **THEN** the Antigravity attempt runs the Antigravity worker in a browser
  allowlisted to the Google authorization host, the Gemini attempt keeps its
  Google hosts, and the OpenAI attempt keeps the default allowlist

### Requirement: Sign-in never activates and the stored account stays consumable

The sign-in SHALL persist only the durable credential and SHALL NOT run
eligibility probes, upstream onboarding, or promo workflows. The stored
account SHALL remain consumable by the existing Antigravity account-activation
and promo services and their existing API endpoints through the persisted
(provider, account key) identity.

#### Scenario: A completed sign-in triggers no activation side effect

- **GIVEN** a sign-in that completed successfully
- **WHEN** the attempt finishes
- **THEN** no activation record, promo record, quota probe, or upstream
  onboarding call was made, and the account is available to the existing
  activation and promo services and endpoints

### Requirement: The stored credential renews through the existing Antigravity client

The stored Antigravity credential SHALL be a durable refresh-token grant
whose renewal is the existing Antigravity client's refresh grant. This change
SHALL persist the refresh token but SHALL NOT wire renewal into serving: a
later serving change owns that wiring and maps an upstream refusal to
`reauth_required`.

#### Scenario: The refresh path stays unwired and typed

- **GIVEN** a stored Antigravity credential with its refresh token
- **WHEN** the serving-side refresh wiring is designed later
- **THEN** it renews through the existing client's refresh grant and maps an
  upstream refusal to re-authentication

### Requirement: Callback history search excludes token parameters

The history finder SHALL match only the pinned callback with authorization code, state and known OAuth metadata fields. It SHALL refuse access, refresh, device and ID token parameters. Gemini's authorization code finder SHALL remain page-local.

#### Scenario: History contains a token parameter

- **GIVEN** a callback URL containing an access, refresh, device or ID token parameter
- **WHEN** the callback finder searches or parses it
- **THEN** the URL is refused and no token reaches the onboarding exchange
