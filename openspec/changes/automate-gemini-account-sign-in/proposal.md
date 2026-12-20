## Why

The Gemini provider is declared (`add-gemini-provider`, `ProviderKey.GEMINI`,
the isolated `app/core/clients/google_oauth.py` PKCE client) but has no
operator-facing onboarding: today a Google refresh token must be pasted by
hand into the autologin record. Operators need the same one-shot experience
Grok and Cursor already have: give the account's email/password (and a TOTP
secret when the account uses an authenticator app) once, and let the local
autologin worker perform the whole Google sign-in -- landing the durable
refresh-token credential without copying an authorization code.

## What Changes

- **Provider-aware autologin records**: ``gemini`` joins ``grok``/``cursor``
  as a record provider (email + password required, TOTP secret optional) in
  the shared provider tables; the optional-2FA import format stays driven by
  the one shared `OPTIONAL_TOTP_PROVIDERS` table. Records of the other
  providers keep their behavior byte-for-byte.
- **Gemini sign-in onboarding service**: a new
  `GeminiSignInOnboardingService` over the existing Google client. The
  bounded process-local flow store keeps the PKCE code verifier and the
  OAuth ``state``; `start_flow` builds the real Google authorization URL
  (manual `codeassist.google.com/authcode` redirect), and `complete_flow`
  runs the server-side authorization-code exchange, requires a durable
  refresh token, proves the identity against the existing userinfo endpoint,
  and persists through the existing encrypted `ProviderAccountOnboardingService`
  keyed by the Google subject. No code or token ever reaches the autologin
  state, a log, or a marker.
- **Attempt-local in-memory completion**: the browser driver hands the
  authorization code it found directly to the attempt-local flow adapter; the
  attempt worker's poll loop waits bounded for that completion. This is not a
  device flow: no general orchestration is added and no loopback server is
  opened. Attempt ownership, cancellation, and the no-late-success checks stay
  in the existing `AttemptWorker`.
- **Gemini sign-in driver**: a `BrowserAutomation` driver with its own pure
  state machine for the Google hosts: email and password pages, an account
  chooser (only an explicit, confirmed tile of the record's email, otherwise
  "use another account"), authenticator-app TOTP (stored secret, fresh-window
  timing, at most one retry), owner-inbox codes, and the consent page. A wrong
  password halts terminally without lockout retries; CAPTCHA, phone
  verification and unknown screens degrade to safe owner help. On the
  `codeassist.google.com/authcode` page the driver extracts the authorization
  code through the login-browser agent's existing `/find` endpoint, exposed
  as a narrow `find_auth_code()` seam on `BrowserAgentClient` that validates
  the strict authorization-code shape and never logs the match.
- **Supervisor dispatch and navigation**: a ``gemini`` record runs the Gemini
  worker in a browser widened to exactly the proven Google hosts
  (``accounts.google.com``, ``codeassist.google.com``) for that attempt only;
  the token and userinfo endpoints stay server-side HTTP calls outside the
  browser's allowlist.

The dashboard import selector and provider badge include Gemini.
Not in this change: wiring the stored Google credential
into serving/refresh scheduling (a later serving change), and any REST
surface for the flow (the local autologin console is the operator surface).

Depends on: `add-gemini-provider` (the declared descriptor and the isolated
Google PKCE client) and the local autologin console stack (providers, store,
supervisor, import).

## Capabilities

### New Capabilities

- `gemini-autologin`: the local autologin worker automates the Google
  email/password sign-in (with TOTP when available) in the login browser and
  lands the durable, refresh-renewable Gemini provider account through the
  existing encrypted onboarding path, without a hand-copied authorization
  code.

### Modified Capabilities

- (none -- the store/import/supervisor provider seams already declared by
  `grok-autologin` and `cursor-autologin` extend to one more declared
  provider; this change keeps the previously declared behavior intact and
  adds the ``gemini`` entries)

## Impact

- Code: new `app/modules/account_providers/gemini_auth.py`, new
  `app/modules/autologin/local/gemini_screens.py` / `gemini_driver.py` /
  `gemini_worker.py`; additive provider entries in
  `app/modules/autologin/local/store.py` / `importer.py` /
  `import_parser.py` (shared optional-TOTP metadata) / `schemas.py`;
  `supervisor.py` (hosts + dispatch); `browser.py` (narrow `find_auth_code`
  seam) and the `BrowserAutomation` protocol. No changes to the existing
  OpenAI, Grok or Cursor flows' behavior, request routing, or route
  registration. `app/core/clients/google_oauth.py` stays unchanged.
- Tests: unit coverage for the pure state machine, the driver (fake browser),
  the worker adapter (fake service), the `/find` seam, the store/import
  provider seams, and the supervisor dispatch + allowlist; integration
  coverage running the real `GeminiSignInOnboardingService` over the real
  database with fake Google clients and a fake browser.
- OpenSpec: this change folder; canonical `gemini-autologin` capability
  created at archive time.
