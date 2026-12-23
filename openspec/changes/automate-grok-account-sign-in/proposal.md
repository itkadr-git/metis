## Why

The xAI (Grok) device-onboarding surface (see `grok-auth`) still asks the
operator to carry the user code by hand: the operator opens the verification
URL in a personal browser, signs in to xAI, types the code, and confirms the
authorization. The local autologin machinery already runs a supervised login
browser with encrypted credentials, attempt ownership, and an owner inbox, but
it is wired to the ChatGPT flow only. Operators need the same one-shot
experience for Grok: give email/password (and a TOTP secret when the account
uses an authenticator app) once, and let the local worker perform the whole
xAI sign-in and device authorization.

## What Changes

- **Provider-aware autologin store**: records carry an optional ``provider``
  (default ``openai``; legacy records without the key stay ``openai``), the
  credential-completeness rule becomes provider-aware (a ``grok`` record needs
  only email and password), and the onboarding marker gains an optional
  provider link (``provider`` + ``provider_account_key``). The provider of an
  existing record is never silently changed. ChatGPT records keep their
  original behavior and marker shape.
- **Provider-local Grok attempt worker**: a builder that reuses the existing
  local `AttemptWorker` with three Grok callbacks -- a device-flow adapter
  over the existing `GrokDeviceOnboardingService` (`start_flow`/`poll_flow`),
  the xAI sign-in driver factory, and an onboarding-link callback. Attempt
  ownership, cancellation, the bounded one-poll-per-iteration loop, and the
  no-late-success checks stay in the existing worker. The durable
  access/refresh/id tokens are persisted ONLY through the existing encrypted
  provider onboarding.
- **Stable subject-keyed onboarding (unchanged contract)**: the Grok service
  keeps keying the provider account by the provider subject and keeps its
  duplicate-identity refusal. A rerun of the same autologin record that signs
  in the same xAI account lands on the same (provider, account key) row
  through the existing idempotent in-place update; the service is not widened.
- **xAI sign-in driver**: a `BrowserAutomation` driver with its own pure state
  machine for the xAI hosts: identifier and password forms (split or
  combined), TOTP, the device user-code entry at the attempt's verification
  URL, the authorize consent, and the success confirmation. Recognition uses
  stable form facts only; a wrong password is a terminal halt without lockout
  retries; TOTP uses the stored secret with fresh-window timing and at most
  one retry, or the existing owner SMS-code inbox when no secret is stored;
  unknown screens degrade to safe owner help.
- **Per-attempt navigation allowlist**: the browser agent client and the
  Chromium launcher accept an explicit ``allowed_hosts`` set; the default
  stays the OpenAI sign-in pair, and a Grok attempt passes its xAI hosts
  (``accounts.x.ai``, ``auth.x.ai``). There is no allow-anything mode.
- **Supervisor dispatch**: the running supervisor picks the worker and the
  browser hosts per record via the store's provider key -- Grok records run
  the Grok worker, Copilot records keep the Copilot worker, and OpenAI records
  keep the existing ChatGPT worker.
- **Import with a provider**: the autologin import accepts an optional
  ``provider`` (default ``openai``), threading it through the local client and
  importer; a new record is created with that provider, and an import whose
  record number already exists under a different provider is an explicit
  error -- never a rewrite. The Grok format allows the optional 2FA secret to
  be omitted; the OpenAI format is unchanged.

The dashboard import selector includes Grok alongside ChatGPT and Copilot.
Not in this change: deleting the linked provider-account row
when an autologin record is purged (the marker keeps the link for a follow-up).

Depends on: `add-grok-provider` / `grok-auth` (the xAI device-onboarding
service and encrypted persistence) and the local autologin console stack.

## Capabilities

### New Capabilities

- `grok-autologin`: the local autologin worker automates the xAI device
  sign-in in the login browser and lands the provider account through the
  existing encrypted onboarding path.

### Modified Capabilities

- (none -- the store's provider seam and the import provider field are covered
  by the new capability's requirements on this change, and the ChatGPT
  autologin behavior is preserved unchanged)

## Impact

- Code: new `app/modules/autologin/local/grok_screens.py`,
  `grok_driver.py`, `grok_worker.py`; additive seams in
  `app/modules/autologin/local/store.py` (provider field, provider-aware
  completeness, marker link), `browser.py` and `launcher.py`
  (``allowed_hosts``), `supervisor.py` (provider dispatch and per-attempt
  hosts), `import_parser.py` / `importer.py` / `client.py` (provider-aware
  import), `app/modules/autologin/schemas.py` (optional ``provider`` on the
  import request and the account view). No changes to request routing, the
  ChatGPT flow's behavior, or any route registration.
- Tests: unit coverage for the pure state machine, the xAI driver (fake
  browser), the worker path (fake Grok service), the store/import seams, the
  allowlist, and the supervisor dispatch; integration coverage running the
  real `GrokDeviceOnboardingService` over the real database with fake xAI
  clients and a fake browser.
- OpenSpec: this change folder; canonical `grok-autologin` capability created
  at archive time.
