## Why

The Antigravity provider is declared (`add-antigravity-auth-usage`,
`ProviderKey.ANTIGRAVITY`, the isolated `app/core/clients/antigravity.py`
PKCE client with its own client id/secret, scopes, eligibility and activation
stack), but its only onboarding path needs a hand-copied authorization code
from the loopback callback address. Operators need the same one-shot
experience Gemini has: give the account's Google email/password (and a TOTP
secret when the account uses an authenticator app) once, and let the local
autologin worker perform the whole Google authorization -- landing the
durable refresh-token credential without carrying an authorization code or
binding a local callback server.

## What Changes

- **Provider-aware autologin records**: ``antigravity`` joins
  ``grok``/``cursor``/``gemini``/``github_copilot`` as a record provider (email + password
  required, TOTP secret optional, existing `require_totp` parser flag). Records of the other providers keep their behavior byte-for-byte.
- **Antigravity sign-in onboarding service over the existing Gemini seams**:
  `AntigravitySignInOnboardingService` subclasses the Google sign-in
  onboarding service (`gemini_auth.GeminiSignInOnboardingService`) through
  narrow provider seams (provider key, authorization-URL builder, code shape,
  exchange/error mapping, fixed messages, an optional strict callback-state
  check). The exchange and refresh run through the unchanged Antigravity
  client -- its own client id/secret/six-scope set and loopback
  `http://localhost:51121/oauth-callback` redirect, never the Gemini CLI
  pair -- the identity proof reuses the existing Google userinfo endpoint,
  and persistence runs through the existing encrypted
  `ProviderAccountOnboardingService` keyed by the Google subject under the
  ``antigravity`` provider key.
- **Loopback callback readback without a host server**: after consent the
  login browser attempts to open the loopback callback address; when Chromium
  replaces it with an error page, the login-browser agent reads the original
  URL through `Page.getNavigationHistory` via `POST /find_history`. A narrow
  `find_oauth_callback()` seam on
  `BrowserAgentClient` sends one repository-fixed pattern and accepts a match
  only when it parses back into exactly that callback with a strict
  authorization-code and state pair. No port is bound and no host script is
  added. The state the service verifies is never published: the driver hands
  (code, state) to the attempt-local adapter, and the service compares the
  state under its flow lock before anything is spent on an exchange.
- **Antigravity sign-in driver**: a thin subclass of the Gemini driver over
  the same `BrowserAutomation` protocol and the same Google screen machine
  (email/password, chooser, TOTP, owner-inbox codes, consent), differing only
  in the completion page: the loopback callback screen read through the new
  seam. A wrong password halts terminally without lockout retries; CAPTCHA
  and unknown screens degrade to safe owner help.
- **Supervisor dispatch and navigation**: an ``antigravity`` record runs the
  Antigravity worker in a browser allowlisted to exactly the host the driver
  itself navigates (`accounts.google.com`) for that attempt only; the
  loopback callback is reached by Google's own redirect and the token,
  userinfo and Cloud Code endpoints stay server-side calls.
- **Activation and promo stay separate**: sign-in only onboards the durable
  credential. It never runs eligibility probes, `onboardUser`, or promo
  workflows; the stored account is consumed by the existing
  `antigravity_account_activation` and `antigravity_promo` services and their
  existing API endpoints.

The dashboard import selector and provider badge include Antigravity.
Not in this change: wiring the stored
Antigravity credential into serving/refresh scheduling, and any new REST
surface for the flow (the existing provider-account API already covers the
stored account; the local autologin console is the operator surface for the
sign-in).

Depends on: `add-antigravity-auth-usage` (the isolated Antigravity PKCE
client, eligibility probes, activation/promo services) and
`automate-gemini-account-sign-in` (the Google sign-in seams this change
parameterizes).

## Capabilities

### New Capabilities

- `antigravity-autologin`: the local autologin worker automates the Google
  email/password sign-in (with TOTP when available) for the Antigravity
  client identity, reads the loopback OAuth callback through a narrow
  credential-safe seam, verifies the expected state before the exchange, and
  lands the durable, refresh-renewable Antigravity provider account through
  the existing encrypted onboarding path.

### Modified Capabilities

- (none -- the store/import/supervisor provider seams already declared by
  `grok-autologin`, `cursor-autologin` and `gemini-autologin` extend to one
  more declared provider; previously declared behavior stays intact)

## Impact

- Code: new `app/modules/account_providers/antigravity_auth.py`, new
  `app/modules/autologin/local/antigravity_screens.py` / `antigravity_driver.py`
  / `antigravity_worker.py`; narrow seams in
  `app/modules/account_providers/gemini_auth.py` (provider-parameterized
  service), `gemini_screens.py` (completion-page predicate) and
  `gemini_driver.py` (flow factory); additive provider entries in
  `app/modules/autologin/local/store.py` / `importer.py` / `import_parser.py`
  / `app/modules/autologin/schemas.py`; `supervisor.py` (hosts + dispatch);
  `browser.py` (narrow `find_oauth_callback` seam). The Antigravity, Gemini,
  OpenAI, Grok and Cursor clients stay unchanged.
- Tests: unit coverage for the callback seam, the antigravity classifier
  completion page, the driver (fake browser), the worker adapter (fake
  service), the service state gate, the store/import provider seams and the
  supervisor dispatch + allowlist; integration coverage running the real
  `AntigravitySignInOnboardingService` over the real database with fake
  Antigravity/Google client entry points and a fake browser.
- OpenSpec: this change folder; canonical `antigravity-autologin` capability
  created at archive time.
