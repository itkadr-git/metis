## Why

The Cursor provider surface (see `add-cursor-account-onboarding`) still
requires a `crsr_...` user API key carried by hand: the operator creates a
key on the Cursor dashboard, pastes it into the onboarding call, and gets a
short-lived access token with no refresh path. Operators need the same
one-shot experience the Grok provider already has: give the account's
email/password (and a TOTP secret when the account uses an authenticator
app) once, and let the local autologin worker perform the whole Cursor
sign-in -- including any two-factor or email verification step -- landing a
durable refresh-token credential without an API key.

## What Changes

- **Deep-control sign-in client**: the isolated Cursor client learns the
  CLI's login handshake -- build the browser-facing login URL from a PKCE
  S256 challenge and a request uuid, poll the bounded token-release endpoint
  (404 pending, 429 rate-limited, released tokens on success, definitive
  rejections as fixed credential-safe failures), and decode identity claims
  from the released session JWT. No endpoint guesswork: the handshake is the
  one the public CLI clients document and use, and no authorization code is
  ever carried through a redirect, so a plain login browser completes the
  whole flow.
- **Sign-in onboarding service**: a bounded, process-local flow store and a
  service whose `start_flow` opens one login handshake and whose `poll_flow`
  runs ONE bounded poll per call. A released login is proved against the
  existing current-period usage endpoint and only then persisted through the
  existing encrypted provider onboarding, keyed by the provider subject from
  the session JWT, with the durable access/refresh pair (+ the id token when
  upstream releases one). The existing API-key exchange onboarding stays
  unchanged.
- **Provider-aware autologin records**: ``cursor`` joins ``grok`` and ``github_copilot`` as a
  record provider (email + password required, TOTP secret optional), the
  optional-2FA import format reuses the existing `require_totp` flag, and the import API accepts
  ``provider=cursor``. Records of other providers keep their behavior
  byte-for-byte.
- **Cursor sign-in driver**: a `BrowserAutomation` driver with its own pure
  state machine for the Cursor hosts: identifier and password forms (split
  or combined), authenticator-app TOTP (stored secret, fresh-window, one
  retry) and email verification codes (always the owner inbox), the login
  approval, and the success confirmation. Recognition uses stable form facts
  only; a wrong password is a terminal halt without lockout retries;
  CAPTCHA and unknown screens degrade to safe owner help.
- **Cursor attempt worker**: an `AttemptWorker` builder reusing the existing
  attempt ownership, cancellation, and no-late-success checks, with the
  sign-in flow adapter, the driver factory, and the onboarding link as
  callbacks. The published attempt state carries the login URL (challenge +
  uuid) and the flow expiry -- never the PKCE verifier or any token.
- **Supervisor dispatch and navigation**: a ``cursor`` record runs the
  Cursor worker in a browser widened to the confirmed login hosts
  (``cursor.com``, ``accounts.spacexsi.com``, ``accounts.x.ai``, and the
  legacy Cursor authenticator) for that attempt only; the API host
  stays unreachable from the login browser because the poll is a server-side
  HTTP call.

The dashboard import selector and provider badge include Cursor.
Not in this change: wiring the stored
refresh token into serving-side refresh scheduling (the existing
`refresh_ide_token` grant stays unwired for Cursor), and REST endpoints for
the sign-in flow (the local autologin console is the operator surface).

Depends on: `add-cursor-provider` / `add-cursor-account-onboarding` (the
isolated Cursor client and encrypted persistence) and the local autologin
console stack (providers, store, supervisor, import).

## Capabilities

### New Capabilities

- `cursor-autologin`: the local autologin worker automates the Cursor
  email/password sign-in in the login browser and lands the durable,
  refresh-renewable provider account through the existing encrypted
  onboarding path, without an API key.

### Modified Capabilities

- (none -- the store/import/supervisor provider seams already declared by
  `grok-autologin` extend to one more declared provider; this change keeps
  the previously declared behavior intact and adds the ``cursor`` entries)

## Impact

- Code: `app/core/clients/cursor.py` (login handshake constants, PKCE login
  URL, bounded GET poll, JWT claims, generalized bounded transport), new
  `app/modules/account_providers/cursor_auth.py`, new
  `app/modules/autologin/local/cursor_screens.py` / `cursor_driver.py` /
  `cursor_worker.py`; additive provider entries in
  `app/modules/autologin/local/store.py` / `importer.py` /
  `import_parser.py` (shared optional-TOTP metadata) / `schemas.py`,
  `supervisor.py` (hosts + dispatch), and a comment refinement on the Cursor
  descriptor. No changes to request routing, the ChatGPT or Grok flows'
  behavior, or any route registration.
- Tests: unit coverage for the client handshake, the pure state machine, the
  driver (fake browser), the worker adapter (fake service), the store/import
  provider seams, and the supervisor dispatch + allowlist; integration
  coverage running the real `CursorSignInOnboardingService` over the real
  database with fake Cursor clients and a fake browser.
- OpenSpec: this change folder; canonical `cursor-autologin` capability
  created at archive time.
