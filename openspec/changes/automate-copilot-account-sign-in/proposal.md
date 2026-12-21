## Why

The GitHub Copilot device-onboarding surface (see `copilot-auth`) still asks
the operator to carry the user code by hand: the operator opens
``https://github.com/login/device`` in a personal browser, signs in, types the
code, and confirms the authorization. The local autologin machinery already
runs a supervised login browser with encrypted credentials, attempt ownership,
and an owner inbox, but it is wired to the ChatGPT flow only. Operators need
the same one-shot experience for GitHub Copilot: give email/password (and a
TOTP secret when the account uses an authenticator app) once, and let the
local worker perform the whole GitHub sign-in and device authorization.

## What Changes

- **Provider-local Copilot attempt worker**: a builder that reuses the
  existing local `AttemptWorker` with three Copilot callbacks -- a
  device-flow adapter over the existing `CopilotDeviceOnboardingService`
  (`start_flow`/`poll_flow`), the GitHub sign-in driver factory, and an
  onboarding-link callback. Attempt ownership, cancellation, the bounded
  one-poll-per-iteration loop, and the no-late-success checks stay in the
  existing worker.
- **GitHub sign-in driver**: a `BrowserAutomation` driver with its own pure
  state machine for ``github.com``: the combined identifier/password form,
  the split identifier and password forms, TOTP, SMS two-factor, the
  device-code page, the authorize consent, and the connected confirmation.
  Wrong GitHub credentials are terminal with a halt (no lockout retries);
  unknown screens degrade to safe owner help; every message is a fixed
  credential-safe string.
- **Two-factor through existing channels**: TOTP from the stored secret (with
  fresh-window timing) or, when no secret is stored or GitHub asks for an SMS
  code, from the existing owner SMS-code inbox. No new SMS backend; an
  undecidable two-factor screen is safe owner help.
- **Provider seam on the autologin store**: records carry an optional
  ``provider`` (default ``openai``), the completeness rule becomes
  provider-aware (a ``github_copilot`` record needs only email and password),
  and the onboarding marker gains an optional provider link
  (``provider`` + ``provider_account_key``). ChatGPT records keep their
  original behavior and marker shape.
- **Stable account key**: the provider account is stored under
  ``local-autologin-{record}``, derived from the autologin record number
  only, so every run of a record updates its one provider row through the
  existing idempotent onboarding path. Only the durable GitHub token is
  persisted (no refresh credential, no identity subject); the Copilot
  session token stays proof-only inside the existing service.
- **Navigation allowlist seam**: the browser agent client and the Chromium
  launcher accept an explicit ``allowed_hosts`` set; the default stays the
  OpenAI sign-in pair, and a Copilot attempt passes ``github.com``.

- **End-to-end provider selection**: the existing batch-import API and UI
  accept ``openai`` (the default) or ``github_copilot``. The supervisor
  selects the matching worker and passes the provider's host allowlist to
  both the browser client and the login-browser container. Importing the same
  email under a different provider is an explicit conflict and cannot mutate
  the existing record.

Depends on: `add-copilot-account-onboarding` (the Copilot device-onboarding
service and proof-gated persistence) and the local autologin console stack.

## Capabilities

### New Capabilities

- `copilot-autologin`: the local autologin worker automates the GitHub Copilot
  device sign-in in the login browser and lands the provider account through
  the existing proof-gated onboarding path.

### Modified Capabilities

- (none -- the autologin store's provider seam is covered by the new
  capability's requirements on this change, and the ChatGPT autologin
  behavior is preserved unchanged)

## Impact

- Code: new `app/modules/autologin/local/github_screens.py`,
  `github_driver.py`, `copilot_worker.py`; additive seams in
  `app/modules/autologin/local/store.py` (provider field, provider-aware
  completeness, marker link), `browser.py` and `launcher.py`
  (``allowed_hosts`` and ``RB_ALLOWED_HOSTS``), provider selection in the
  supervisor and existing batch-import API/UI. No changes to `app/main.py`,
  the ChatGPT/Grok/Cursor flows, or route registration.
- Tests: unit coverage for the pure state machine, the GitHub driver (fake
  browser), the worker path (fake Copilot service), provider-aware import,
  supervisor routing and browser allowlists; integration coverage running the
  real `CopilotDeviceOnboardingService` over the real database with fake
  GitHub/Copilot clients and a fake browser, plus API request coverage.
- OpenSpec: this change folder; canonical `copilot-autologin` capability
  created at archive time.
- Documentation: `docs/copilot-autologin.md`, linked from `docs/index.md` and
  back to the owning capability.
