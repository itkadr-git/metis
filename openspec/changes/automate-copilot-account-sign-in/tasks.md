## 1. Worker wiring

- [x] 1.1 Add `LocalCopilotDeviceOAuthFlow`: `start` opens one Copilot device
  flow under the record's stable account key and publishes the verification
  URL, user code, and deadline to the attempt state; `poll` runs one bounded
  `poll_flow` per loop iteration, keeps the flow pending on pendings and
  retryable transport failures, checks ownership before any late success, and
  maps terminal outcomes onto fixed credential-safe driver failures.
- [x] 1.2 Open one background session per poll call
  (`open_copilot_onboarding_service`), mirroring the request-scoped context,
  so no `AsyncSession` is shared across concurrent tasks.
- [x] 1.3 Add the onboarding-link callback `onboard_local_copilot` over a
  secret-free summary and `build_local_copilot_attempt_worker` reusing the
  existing `AttemptWorker` callbacks (device-flow adapter, GitHub driver
  factory, link callback).

## 2. GitHub driver

- [x] 2.1 Add the pure classifier and flow (`github_screens.py`): combined
  identifier/password form, split forms, TOTP, SMS, device-code page, authorize
  consent, connected confirmation; fixed credential-safe failure and help
  messages; permanent wrong-password/bad-TOTP failures.
- [x] 2.2 Add `GitHubSignInDriver` over the existing `BrowserAutomation`
  protocol with the same heartbeat/owner-wait/park discipline, fresh-window
  TOTP timing, owner SMS-code inbox consumption, focus fallbacks for GitHub's
  field names, and no secret in any state, log, or message.
- [x] 2.3 Add the navigation allowlist seam: `BrowserAgentClient` and
  `ChromiumBrowserFactory.start` accept ``allowed_hosts`` with the current
  OpenAI default.

## 3. Store provider seam

- [x] 3.1 Add the optional record ``provider`` (``openai`` default, validated)
  and the provider-aware completeness rule; ``github_copilot`` records need
  only email and password; legacy records keep the original rule.
- [x] 3.2 Add the optional provider link to the onboarding marker
  (``provider``, ``provider_account_key``) and expose it in the marker view
  only when present.

## 4. End-to-end provider selection

- [x] 4.1 Add ``provider`` to the existing batch-import schema, client,
  importer, and five-locale UI with ``openai`` as the default; reject an
  existing email under another provider before mutating any record.
- [x] 4.2 Route supervisor attempts by the persisted provider, pass
  ``github.com`` only for Copilot, and forward the same allowlist to the
  login-browser container through ``RB_ALLOWED_HOSTS`` with
  ``RB_ALLOW_ANY=0`` unchanged.
- [x] 4.3 Document the operator flow, credentials, failure handling, durable
  token persistence, and browser network boundary in `docs/`.

## 5. Tests

- [x] 5.1 Pure state-machine coverage: screen classification, error phrase
  scoping, combined-form sequencing, silent-stuck help, TOTP retry then
  terminal, secretless owner request, SMS routing, device-code rejection
  handling, consent click, connected confirmation, unknown-screen grace,
  rate-limit fail-fast.
- [x] 5.2 Driver coverage with a fake browser: full sign-in path
  (email/password/TOTP/user code/authorize), wrong-password terminal with a
  single typing and record halt, fresh-window TOTP timing, secretless owner
  inbox flow, unknown-screen parking without credential echo, dead browser
  failure.
- [x] 5.3 Worker coverage with a fake Copilot service: complete sign-in
  linking the provider account, proof-failure atomicity (no marker write,
  attempt unsettled), terminal outcome mapping, no-late-success on an
  attempt replacement, cancellation cancelling the pending poll, driver
  failure awaiting the poll, secret-free state and logs.
- [x] 5.4 Store seam coverage: openai completeness rule unchanged,
  ``github_copilot`` email+password claiming, unknown provider refusal,
  legacy registry defaults, provider link persistence and legacy marker shape.
- [x] 5.5 Integration over the real service and database with fake
  GitHub/Copilot clients and a fake browser: durable-token-only persistence
  (ciphertext, no refresh, no identity subject), stable account key across
  reruns with one row, proof-failure atomicity, secret-free state, marker,
  and logs.

## 6. Verification

- [x] 6.1 Run the new unit suites, the touched autologin suites, the new
  integration suite, API tests, and frontend provider-selection tests green.
- [x] 6.2 Run ``ruff check`` and ``ruff format --check`` plus the type
  checker over the changed modules.
- [x] 6.3 Validate the change in OpenSpec strict mode and keep the canonical
  specs validation green.
