## Purpose

Define local Cursor credential sign-in, encrypted onboarding, and provider-specific navigation.

## Requirements

### Requirement: The local autologin worker automates the Cursor sign-in

The Cursor autologin attempt SHALL run through the existing attempt worker,
reusing its ownership, cancellation, and single-active rule. The operator
SHALL supply the account's email/password once, and the login browser SHALL
perform the whole deep-control sign-in without a manual code transfer and
without a `crsr_...` API key. Two-factor and email verification steps follow
their own requirements below.

#### Scenario: A complete sign-in lands the durable provider account

- **GIVEN** a claimed Cursor autologin record with stored credentials, a
  scripted Cursor sign-in, and a released login
- **WHEN** the attempt completes
- **THEN** the durable access/refresh (+ id when released) tokens are
  persisted through the existing encrypted onboarding path under the
  provider subject, the record's onboarding marker is done with the
  provider link, and the attempt is finished done

#### Scenario: Tokens persist only through the encrypted onboarding path

- **GIVEN** a token-release poll that returned the durable tokens
- **WHEN** the outcome is recorded
- **THEN** the token values exist only as encrypted provider-onboarding
  persistence, and no autologin state, log, marker, or summary carries them

#### Scenario: A cancelled attempt cancels the pending poll

- **GIVEN** an attempt whose browser driver is still running
- **WHEN** the attempt task is cancelled
- **THEN** the pending login poll is cancelled and awaited, and no
  onboarding write happens

#### Scenario: A late success is dropped

- **GIVEN** a login poll that settles after the attempt lost ownership
- **WHEN** the adapter observes the settled outcome
- **THEN** the summary never reaches the onboarding link and the attempt
  fails with the ownership conflict

#### Scenario: A poll heartbeat preserves the owner-visible step

- **GIVEN** a driver that reported `need_help` with the `captcha` step
- **WHEN** the concurrent login poll sends a heartbeat without a new status
- **THEN** the attempt keeps the help state and CAPTCHA step instead of
  displaying the poll step

### Requirement: The sign-in flow releases tokens through a bounded poll

The sign-in service SHALL release the tokens through bounded polls of one
login handshake whose login URL carries only a PKCE S256 challenge and a
request uuid. The matching verifier SHALL stay in the bounded flow store
and never enter a response, log line, or the autologin state. A released
login SHALL be proved against the existing usage endpoint before
persistence.

#### Scenario: A released login is proved before persistence

- **GIVEN** a poll that released the tokens
- **WHEN** the usage proof against the current-period endpoint fails
- **THEN** the flow turns terminal with a fixed safe message, no provider
  row is written, and the released tokens are not stored

#### Scenario: The published login URL carries no secret

- **GIVEN** a started attempt
- **WHEN** the attempt state is read during the sign-in
- **THEN** it carries the login URL (challenge and request uuid only) and
  the flow expiry, and no verifier or token appears anywhere in the state

#### Scenario: A lost flow fails fast

- **GIVEN** an attempt whose flow id the process no longer knows (restart)
- **WHEN** the adapter polls the flow
- **THEN** the attempt fails with a fixed safe message instead of
  navigating anywhere

### Requirement: The Cursor driver automates the sign-in screens

The driver SHALL navigate to the attempt's login URL, sign in over the
identifier and password forms (split or combined), answer an
authenticator-app prompt from the stored secret with fresh-window timing
and at most one retry, answer an email verification prompt from the owner
inbox, press the login approval, and stop at the success confirmation.
Recognition SHALL use stable form facts and SHALL cover the observed
Cursor transitions.

#### Scenario: An already-signed-in profile skips the login form

- **GIVEN** a browser profile with a Cursor session
- **WHEN** the driver reaches the login URL
- **THEN** the login approval is pressed and the success confirmation is
  awaited without any credential typing

#### Scenario: An email verification code comes from the owner inbox

- **GIVEN** a verification prompt whose code Cursor sent to the mailbox
- **WHEN** the driver cannot compute it
- **THEN** the attempt requests the code through the existing owner inbox
  and types the operator-supplied value once it arrives

#### Scenario: A secretless two-factor prompt asks the owner

- **GIVEN** a record without a stored TOTP secret facing an
  authenticator-app prompt
- **WHEN** the driver cannot answer it itself
- **THEN** the attempt requests the code through the existing owner inbox
  instead of guessing

### Requirement: Wrong credentials stop the attempt without lockout retries

A rendered wrong-password error SHALL fail the attempt terminally with a
halt so automatic retries are refused, and the driver SHALL NOT retype the
password after that failure.

#### Scenario: One wrong password ends the attempt

- **GIVEN** stored credentials whose password Cursor rejects
- **WHEN** Cursor renders the wrong-password error
- **THEN** the attempt fails terminally with the password typed exactly
  once and the record is halted against automatic retries

### Requirement: Undecidable screens degrade to safe owner help

A screen the state machine cannot classify SHALL hold the attempt in owner
help with a fixed message after a grace period, leaving the browser open.
A recognized CAPTCHA challenge SHALL move the attempt to owner help and
SHALL NOT retype or resubmit the password while the challenge remains. No
state field, log line, error message, or summary SHALL carry a password, a
TOTP value, the PKCE verifier, or any token; the login URL is an
operator-facing fact and the only published flow value.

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
Cursor host and a matching visible input before typing. It SHALL NOT use a
raw Return fallback when no submit control is available, and a credential
or code SHALL never be typed into a page on a foreign host.

#### Scenario: Focus lands on a foreign page

- **GIVEN** a form that changes to a non-Cursor page during focus
- **WHEN** the driver performs its post-focus check
- **THEN** the attempt fails safely and the credential is not typed

### Requirement: Reruns keep the subject-keyed onboarding and its duplicate protection

The service SHALL key the provider account by the provider subject decoded
from the released session JWT and SHALL keep refusing a duplicate identity
claimed under a different account key. A rerun of the same autologin record
that signs in the same Cursor identity SHALL update the one subject-keyed
row in place, and the record's marker SHALL carry the linked account key.

#### Scenario: A rerun updates one row

- **GIVEN** a record that completed sign-in before with a given Cursor
  identity
- **WHEN** the operator runs the attempt again with the same identity
- **THEN** both login handshakes run under the same subject key and the
  provider store still holds exactly one row for it

#### Scenario: A subject claimed under another account key is refused

- **GIVEN** a provider row that already claims the subject under an
  operator-chosen account key
- **WHEN** a sign-in releases tokens for the same subject
- **THEN** the flow turns terminal with a safe message and the store keeps
  exactly the pre-existing row

### Requirement: The provider seam keeps the existing autologin behavior intact

A ``cursor`` record SHALL require only email and password (TOTP secret
optional), and the import format MAY omit the secret for the providers
other than OpenAI. Records of the ``openai``
default, ``grok`` and ``github_copilot`` providers SHALL keep their original completeness rule,
format, and behavior byte-for-byte, and the provider of an existing record
SHALL NOT be silently changed.

#### Scenario: A Cursor batch creates Cursor records

- **GIVEN** a Cursor import of ``email;password`` lines
- **WHEN** the import runs
- **THEN** each created record carries the ``cursor`` provider, its stored
  credentials omit the TOTP secret, and the records join the login queue

#### Scenario: Legacy records behave unchanged

- **GIVEN** records created before this change under ``openai``, ``grok`` or ``github_copilot``
- **WHEN** completeness, claiming, importing, and marker views are
  evaluated
- **THEN** they answer exactly as before this change existed

### Requirement: The supervisor routes Cursor attempts by the record's provider

The supervisor SHALL run a ``cursor`` record with the Cursor worker and
widen the login browser's navigation to the Cursor login hosts
(``cursor.com``, ``www.cursor.com``, ``accounts.spacexsi.com``,
``accounts.x.ai``, ``authenticator.cursor.sh``) for that attempt only; the token
release endpoint SHALL stay a server-side HTTP call outside the browser's
allowlist.

#### Scenario: The supervisor routes by provider

- **GIVEN** a Cursor record, a Grok record, a Copilot record, and an OpenAI record
- **WHEN** attempts start for each
- **THEN** the Cursor attempt runs the Cursor worker in a browser widened
  to the Cursor hosts, the Grok attempt keeps the xAI hosts, Copilot keeps GitHub, and the
  OpenAI attempt keeps the default allowlist

### Requirement: The stored credential renews through the documented refresh grant

The stored Cursor credential SHALL be a durable refresh-token grant whose
renewal is the existing documented `refresh_token` grant to the Cursor
token endpoint, using the established public Cursor application id from the
existing client. This change SHALL persist the refresh token but SHALL NOT wire
renewal into serving: a session upstream refuses to renew (including a
DPoP-bound token a plain grant cannot renew) is later serving wiring's
`reauth_required`, never a retried failure.

#### Scenario: The refresh path stays unwired and typed

- **GIVEN** a stored Cursor login credential with its refresh token
- **WHEN** the serving-side refresh wiring is designed later
- **THEN** it renews through the existing client's refresh grant with the
  login's client id and maps an upstream refusal to re-authentication
