## 1. Browser callback seam

- [x] 1.1 Add the narrow `find_oauth_callback()` finder to
      `BrowserAgentClient` (repository-fixed pattern from the Antigravity
      client's callback constants, strict URL/code/state re-parse, no
      logging) with unit tests: found/not-found mapping, request shape,
      malformed/foreign match refusals

## 2. Google sign-in seams

- [x] 2.1 Add the completion-page predicate seam to `gemini_screens`
      (`classify` + `GeminiFlow`, Gemini default unchanged) and the flow
      factory seam to `GeminiSignInDriver`; add the provider seams and the
      optional callback-state gate to `GeminiSignInOnboardingService`
- [x] 2.2 Keep the Gemini unit and integration suites green unchanged

## 3. Antigravity onboarding service

- [x] 3.1 Add `AntigravitySignInOnboardingService` over the existing
      Antigravity client entry points (own bounded flow store, loopback
      authorization URL, code shape, strict state gate, Antigravity
      exchange/error mapping, fixed message table)
- [x] 3.2 Integration tests over the real database: durable tokens under the
      subject key for the ``antigravity`` provider, idempotent rerun,
      duplicate-identity refusal, wrong-state and malformed-callback
      refusals writing nothing, missing refresh and identity-proof failure
      atomicity, cancellation and no-late-success, secret-free surfaces

## 4. Browser driver, worker and provider threading

- [x] 4.1 Add `antigravity_screens` (loopback callback predicate + flow
      subclass), `antigravity_driver` (completion-step override) and
      `antigravity_worker` (attempt-local code+state handoff, onboarding
      link, builder) reusing the Google screen machine and `AttemptWorker`
- [x] 4.2 Thread ``antigravity`` through the store (providers, required
      credentials, hint), importer, the shared `OPTIONAL_TOTP_PROVIDERS`
      metadata, the import schema pattern, and the supervisor hosts +
      dispatch
- [x] 4.3 Unit tests: classifier completion page, driver happy path with the
      (code, state) handoff, wrong-state refusal at the adapter, foreign
      page focus refusal, terminal wrong password, owner-wait park, adapter
      success/no-late-success/terminal mapping/capacity/lost flow/rerun
      link, provider dispatch and browser hosts, import provider entries

## 5. OpenSpec and verification

- [x] 5.1 This change folder with delta requirements
- [x] 5.2 Targeted suites, ruff check/format, ty, strict OpenSpec validation
