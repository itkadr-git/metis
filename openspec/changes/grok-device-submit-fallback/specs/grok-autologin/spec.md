## MODIFIED Requirements

### Requirement: CAPTCHA stops automatic credential submission

The confirmed Cloudflare human-verification challenge SHALL allow at most three Turnstile clicks through the existing browser action before moving the attempt to owner help with a fixed message. The driver SHALL NOT retype or resubmit the password while the challenge remains.

#### Scenario: Cloudflare requires the owner

- **GIVEN** the combined sign-in form after a Cloudflare challenge appears
- **WHEN** the driver recognizes the challenge
- **THEN** it tries at most three existing captcha clicks and leaves the browser open for the owner
- **AND** the password submission count does not increase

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


### Requirement: The xAI driver automates the sign-in screens

The driver SHALL use the captured verification URL, dismiss cookies, choose email sign-in, complete split or combined credentials, enter the device code and consent, and stop at success. Recognition SHALL use stable form facts and confirmed transitions. Device submission SHALL insert the user code through CDP without hyphens and try native and text controls for `continue`, `next`, `submit`, and confirmation variants; raw Return is forbidden without a safe control.

#### Scenario: An already-signed-in profile skips the login form

- **GIVEN** a browser profile with an xAI session
- **WHEN** the driver reaches the verification URL
- **THEN** the user code is entered and the consent confirmed without any credential typing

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

- **GIVEN** the confirmed xAI screen with `Login with email` and other sign-in methods, with or without the cookie banner
- **WHEN** the driver processes the screen
- **THEN** it dismisses the banner when present and chooses email sign-in instead of degrading the known screen to owner help

#### Scenario: A lost link fails fast

- **GIVEN** an attempt whose state lost the verification URL
- **WHEN** the driver starts
- **THEN** the attempt fails with a fixed safe message and navigates nowhere


## ADDED Requirements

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
