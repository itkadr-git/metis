## 1. Store provider seam

- [x] 1.1 Add the provider field to `LocalAutologinStore.create_account`
      (default ``openai``, unknown providers refused), the
      `account_provider` reader with the legacy ``openai`` default, and the
      provider-aware credential-completeness rule and claim hint
- [x] 1.2 Add the optional provider link to the onboarding marker
      (`provider` + `provider_account_key`) without changing the ChatGPT
      marker shape

## 2. xAI recognition and driver

- [x] 2.1 `grok_screens.py`: pure classifier (credentials/email/password/
      totp/device_code/consent/device_done/loading/unknown), fixed error
      tables, and the per-attempt `GrokFlow` state machine with bounded
      retries
- [x] 2.2 `grok_driver.py`: `BrowserAutomation` driver with the existing
      heartbeat/owner-wait/park discipline, fresh-window TOTP, owner-inbox
      code entry, and the stable verification-URL navigation

## 3. Grok attempt worker

- [x] 3.1 `grok_worker.py`: device-flow adapter over
      `GrokDeviceOnboardingService` (start publishes verification facts; poll
      drives one bounded `poll_flow` per iteration), secret-free success
      summary, onboarding-link callback, and the attempt-worker builder
- [x] 3.2 Keep the subject-keyed onboarding contract (no service change) and
      document the rerun semantics

## 4. Navigation allowlist and dispatch

- [x] 4.1 `browser.py` + `launcher.py`: `allowed_hosts` with the OpenAI
      default and construction-time validation
- [x] 4.2 `supervisor.py`: per-record worker dispatch (Grok worker vs
      existing ChatGPT worker) and per-attempt browser hosts; no
      allow-anything mode

## 5. Import with a provider

- [x] 5.1 `import_parser.py`: provider-aware parsing (Grok optional 2FA
      secret; OpenAI format unchanged)
- [x] 5.2 `importer.py` + `client.py` + `schemas.py`: provider threading,
      explicit cross-provider conflict, provider on the account view and the
      import request

## 6. Tests

- [x] 6.1 Unit: classifier and state machine, driver over a fake browser
      (happy path, wrong password, TOTP secret/inbox, unknown screens,
      secret-free state), worker over a fake Grok service (success, pending,
      terminal outcomes, capacity, flow loss, no-late-success), store
      provider seam, allowlist, supervisor dispatch, import provider/conflict
- [x] 6.2 Integration: real `GrokDeviceOnboardingService` + real database +
      fake xAI clients and browser -- durable-token persistence under the
      subject key, idempotent rerun, denied outcome writing nothing,
      secret-free surfaces

## 7. Verification

- [x] 7.1 `pytest` unit + integration for the touched surfaces (throwaway
      `CODEX_LB_TEST_DATABASE_URL`)
- [x] 7.2 `ruff check` + `ruff format --check` + `ty` on the touched files
- [x] 7.3 OpenSpec change validation (structure and strictness)
