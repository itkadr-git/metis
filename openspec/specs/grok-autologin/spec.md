## Purpose

Define local browser-based Grok device sign-in, provider dispatch, and safe credential import and persistence.

## Requirements

### Requirement: The local autologin worker automates the Grok device sign-in

The Grok autologin attempt SHALL run through the existing attempt worker,
reusing its ownership, cancellation, and single-active rule, with the
device-flow adapter, the xAI sign-in driver, and the onboarding link as its
callbacks. The operator SHALL supply the account's email/password once (a
TOTP secret only when the account uses an authenticator app), and the login
browser SHALL perform the whole device authorization without a manual code
transfer.

#### Scenario: A complete sign-in lands the provider account

- **GIVEN** a claimed Grok autologin record with stored credentials and a
  scripted xAI sign-in
- **WHEN** the attempt completes
- **THEN** the durable tokens are persisted through the existing encrypted
  onboarding path under the provider subject, the record's onboarding marker
  is done with the provider link, and the attempt is finished done

#### Scenario: Tokens persist only through the encrypted onboarding path

- **GIVEN** a token poll that returned the durable xAI tokens
- **WHEN** the outcome is recorded
- **THEN** the access/refresh/id token values exist only as encrypted
  provider-onboarding persistence, and no autologin state, log, or marker
  carries them

#### Scenario: A cancelled attempt cancels the pending poll

- **GIVEN** an attempt whose browser driver is still running
- **WHEN** the attempt task is cancelled
- **THEN** the pending device-flow poll is cancelled and awaited, and no
  onboarding write happens

#### Scenario: A late success is dropped

- **GIVEN** a token poll that settles after the attempt lost ownership
- **WHEN** the adapter observes the settled outcome
- **THEN** the summary never reaches the onboarding link and the attempt
  fails with the ownership conflict

### Requirement: The xAI driver automates the sign-in screens

The driver SHALL use the captured verification URL, dismiss cookies, choose email sign-in, complete split or combined credentials, enter the device code and consent, and stop at success. Recognition SHALL use stable form facts and confirmed transitions. Device submission SHALL insert the user code through CDP without hyphens and try native and text controls for `continue`, `next`, `submit`, and confirmation variants; raw Return is forbidden without a safe control.

#### Scenario: An already-signed-in profile skips the login form

- **GIVEN** a browser profile with an xAI session
- **WHEN** the driver reaches the verification URL
- **THEN** the user code is entered and the consent confirmed without any
  credential typing

#### Scenario: Device form submits through next

- **GIVEN** a device form without a native submit control and with a visible `next` control
- **WHEN** the stored user code has been typed
- **THEN** the driver clicks `next` and continues to consent without a raw Return

#### Scenario: No safe submit control

- **WHEN** neither the native form nor any recognized text control can submit the device form
- **THEN** the attempt fails with the fixed safe error and never falls back to raw Return
- **AND** a fresh post-input snapshot drives the diagnostic log with only button labels, input types and filled flags, without values, URL or credentials

#### Scenario: The operator sees the verification facts

- **GIVEN** a started attempt
- **WHEN** the attempt state is read during the sign-in
- **THEN** it carries the xAI verification URL and the user code

#### Scenario: The observed email-method screen does not stall

- **GIVEN** the confirmed xAI screen with `Login with email` and other sign-in
  methods, with or without the cookie banner
- **WHEN** the driver processes the screen
- **THEN** it dismisses the banner when present and chooses email sign-in
  instead of degrading the known screen to owner help

#### Scenario: A lost link fails fast

- **GIVEN** an attempt whose state lost the verification URL
- **WHEN** the driver starts
- **THEN** the attempt fails with a fixed safe message and navigates nowhere

### Requirement: Wrong credentials stop the attempt without lockout retries

A rendered wrong-password error SHALL fail the attempt terminally with a halt
so automatic retries are refused, and the driver SHALL NOT retype the password
after that failure.

#### Scenario: One wrong password ends the attempt

- **GIVEN** stored credentials whose password xAI rejects
- **WHEN** xAI renders the wrong-password error
- **THEN** the attempt fails terminally with the password typed exactly once
  and the record is halted against automatic retries

### Requirement: Two-factor codes come from the stored secret or the owner inbox

The driver SHALL answer an authenticator-app prompt from the record's stored
TOTP secret with fresh-window timing and at most one retry before a terminal
failure. When no secret is stored, the driver SHALL request the code through
the existing owner SMS-code inbox and type the supplied value. An undecidable
code screen SHALL be safe owner help.

#### Scenario: A secretless record asks the owner

- **GIVEN** a Grok record without a stored TOTP secret facing a two-factor
  prompt
- **WHEN** the driver cannot answer it itself
- **THEN** the attempt reports the code request through the existing inbox
  state and types the operator-supplied code when it arrives

#### Scenario: A rejected code is not guessed twice

- **GIVEN** a two-factor prompt whose stored-secret code xAI rejects
- **WHEN** the retry with a fresh window is also rejected
- **THEN** the attempt fails terminally and no further codes are typed

### Requirement: Undecidable screens degrade to safe owner help

A screen the state machine cannot classify SHALL hold the attempt in owner
help with a fixed message after a grace period, leaving the browser open. No
state field, log line, error message, or summary SHALL carry a password, a
TOTP value, the device code, or any token; the verification URL and user code
are operator-facing facts and are the only published flow values.

#### Scenario: An unknown page parks safely

- **GIVEN** the browser showing a page the classifier does not recognize
- **WHEN** the grace period passes
- **THEN** the attempt reports owner help with a fixed message and every
  captured state, log, and summary is free of credentials

### Requirement: CAPTCHA stops automatic credential submission

The confirmed Cloudflare human-verification challenge SHALL allow at most three Turnstile clicks through the existing browser action before moving the attempt to owner help with a fixed message. The driver SHALL NOT retype or resubmit the password while the challenge remains.

#### Scenario: Cloudflare requires the owner

- **GIVEN** the combined sign-in form after a Cloudflare challenge appears
- **WHEN** the driver recognizes the challenge
- **THEN** it leaves the browser open for the owner and keeps the password
  submission count unchanged

#### Scenario: Turnstile is inside a closed shadow root

- **GIVEN** a Cloudflare iframe nested in a closed shadow root
- **WHEN** the browser agent receives the captcha action
- **THEN** it locates the iframe through CDP and clicks its measured coordinates

#### Scenario: Turnstile is not available

- **WHEN** the browser agent cannot locate a visible Cloudflare iframe
- **THEN** it reports `false` without clicking fixed fallback coordinates

#### Scenario: Cloudflare reports a failed verification

- **GIVEN** the filled sign-in form says `Verification failed`
- **WHEN** the driver classifies the page
- **THEN** it keeps the page in the captcha path and does not submit Login again

### Requirement: Optional YesCaptcha completes Turnstile

When `YESCAPTCHA_CLIENT_KEY` or `YESCAPTCHA_API_KEY` is configured, the browser agent SHALL request a solution with the extracted sitekey and the current allowlisted sign-in origin (`https://accounts.x.ai`, `https://auth.openai.com` or `https://chatgpt.com`), inject the token into the Turnstile response field and only then submit Login. Without a key it SHALL keep the bounded coordinate-click behavior. Keys and solver tokens SHALL NOT appear in action results or logs.

#### Scenario: YesCaptcha returns a solution

- **GIVEN** a configured key, a Turnstile sitekey and a ready solver result
- **WHEN** the browser agent handles the captcha action
- **THEN** it injects the solver token before Login and does not click fixed coordinates

#### Scenario: OpenAI requires Turnstile

- **GIVEN** a configured key and an `https://auth.openai.com` sign-in page
- **WHEN** YesCaptcha creates the task
- **THEN** `websiteURL` is the OpenAI origin rather than the xAI origin

#### Scenario: YesCaptcha fails

- **WHEN** the solver returns an error or no token
- **THEN** the agent reports `false` without clicking or submitting Login

### Requirement: YesCaptcha settings remain encrypted

The existing autologin settings API and panel SHALL save the YesCaptcha key in the existing encrypted settings store and expose only `yescaptcha_key_set`. Browser creation SHALL prefer the stored key over the process environment and pass it only to the create operation without argv, logs or later Docker command environments.

#### Scenario: The operator saves a key

- **WHEN** the operator submits a YesCaptcha key in autologin settings
- **THEN** it is stored encrypted and subsequent responses contain only `yescaptcha_key_set=true`

#### Scenario: A stored key is used

- **GIVEN** a saved YesCaptcha key
- **WHEN** a Grok browser is created
- **THEN** only the create environment receives the stored key without exposing its value

### Requirement: Browser navigation changes block secret input

After focusing a field, the driver SHALL re-read the page and verify both an
xAI host and a matching visible input before typing. It SHALL NOT use a raw
Return fallback when no submit control is available.

#### Scenario: Focus lands on a foreign page

- **GIVEN** a device form that changes to a non-xAI page during focus
- **WHEN** the driver performs its post-focus check
- **THEN** the attempt fails safely and the user code or credential is not typed

### Requirement: Reruns keep the subject-keyed onboarding and its duplicate protection

The Grok service SHALL keep keying the provider account by the provider
subject and SHALL keep refusing a duplicate identity claimed under a different
account key. A rerun of the same autologin record with the same xAI identity
SHALL update the one subject-keyed row in place through the existing
idempotent onboarding path, and the record's marker SHALL carry the linked
account key. The worker SHALL NOT derive the account key from the record
number, the device code, or any token.

#### Scenario: A rerun updates one row

- **GIVEN** a record that completed sign-in before with a given xAI identity
- **WHEN** the operator runs the attempt again with the same identity
- **THEN** both device authorizations run under the same subject key and the
  provider store still holds exactly one row for it

#### Scenario: A different identity on rerun lands on its own row

- **GIVEN** a record that completed sign-in before
- **WHEN** a rerun signs in a different xAI identity
- **THEN** the new identity lands on its own subject-keyed row and the marker
  points at the new link, with no record rewritten

### Requirement: The provider seam keeps the existing autologin behavior intact

The store's provider field SHALL be optional with the ``openai`` default:
records created without a provider, and their onboarding markers, SHALL keep
the original completeness rule (email, password, and TOTP secret required)
and the original marker shape. A ``grok`` record SHALL require only email and
password. The provider of an existing record SHALL NOT be silently changed:
no store, import, or credential-save path SHALL rewrite it.

#### Scenario: Legacy records behave unchanged

- **GIVEN** a record created before the provider seam, with no provider key
- **WHEN** completeness, claiming, and marker views are evaluated
- **THEN** they answer exactly as before the seam existed

#### Scenario: The provider of an existing record is never rewritten

- **GIVEN** a record that already carries a provider key
- **WHEN** credentials are re-saved or an import of another provider matches
  it
- **THEN** the record's provider stays as stored and the mismatched import
  batch fails explicitly before any record changes

### Requirement: The supervisor routes attempts by the record's provider

The supervisor SHALL use the xAI worker for `grok` and the ChatGPT worker for `openai`. The browser allowlist SHALL be limited to the corresponding provider's hosts; the launcher SHALL pass that set as `RB_ALLOWED_HOSTS` with `RB_ALLOW_ANY=0`. An unavailable provider MUST NOT be dispatched.

#### Scenario: The supervisor routes by provider

- **GIVEN** a Grok record and an OpenAI record
- **WHEN** attempts start for both
- **THEN** the Grok attempt uses the xAI worker and xAI hosts and the OpenAI attempt uses the ChatGPT worker with the default allowlist

### Requirement: The autologin import carries an explicit provider

Import SHALL accept `openai` (default) or `grok` and pass the provider through to new records. Grok SHALL allow omission of the 2FA secret; OpenAI SHALL require it. A match under a different provider SHALL reject the batch before mutation, naming the two providers for recognized identities. Unknown provider values and credentials MUST NOT be echoed.

#### Scenario: A Grok batch creates Grok records

- **GIVEN** a Grok import of `email;password` lines
- **WHEN** the import runs
- **THEN** each created record carries the `grok` provider, its stored credentials omit the TOTP secret, and the records join the login queue

#### Scenario: A cross-provider match conflicts explicitly

- **GIVEN** a record that already exists under `openai`
- **WHEN** a Grok import matches the same record
- **THEN** the batch fails with HTTP 409 and an explicit error naming both providers; the record keeps its provider and credentials
- **AND** earlier lines of the batch and accompanying SMS links have not been applied

### Requirement: An unknown stored provider fails closed

A stored provider outside the declared set SHALL raise an error instead of
falling back to ChatGPT or another provider.

#### Scenario: A corrupt provider is refused

- **GIVEN** a registry record whose stored provider is unknown
- **WHEN** the supervisor or store resolves that record's provider
- **THEN** resolution fails before credentials are sent to any sign-in service


### Requirement: Direct password SSO onboarding uses a browser fallback

When YesCaptcha is configured, Grok autologin SHALL first attempt `email/password → SSO → Build OAuth` before starting Chromium and SHALL use the existing browser worker when the direct path is unavailable. Password and raw SSO values SHALL NOT be persisted or logged. Solver failures SHALL NOT be classified as incorrect credentials.

#### Scenario: Direct login succeeds

- **GIVEN** valid credentials and a successful solver response
- **WHEN** SSO conversion returns OAuth tokens
- **THEN** the tokens are persisted once through the existing encrypted onboarding and the attempt finishes without starting Chromium or requesting owner browser input

#### Scenario: Direct path is unavailable

- **GIVEN** a missing key or solver/transport failure
- **WHEN** the direct worker cannot proceed
- **THEN** the same owned attempt continues through the existing browser worker without incrementing failures

#### Scenario: Credentials are rejected

- **GIVEN** the password-login endpoint explicitly rejects the credentials
- **WHEN** the direct worker handles the response
- **THEN** it stops without a browser retry or a second credential submission

### Requirement: SSO conversion is bounded and ownership-safe

SSO conversion SHALL use only allowlisted xAI endpoints and the official device flow, honor cancellation and polling timeouts, and persist success only while the original attempt is still owned. No late success may overwrite state after cancellation or replacement.

#### Scenario: Attempt is cancelled during direct login

- **GIVEN** a direct password login in progress
- **WHEN** the attempt is cancelled or replaced
- **THEN** network work stops and no onboarding marker or success state is written

#### Scenario: Solver exceeds its deadline

- **GIVEN** a solver that remains pending beyond the configured deadline
- **WHEN** the direct worker reaches the deadline
- **THEN** it stops polling and falls back to the browser without exposing the key or SSO material
