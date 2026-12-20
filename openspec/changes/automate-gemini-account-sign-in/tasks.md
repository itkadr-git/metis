## 1. Browser /find seam

- [x] 1.1 Add the narrow `find_auth_code()` finder to `BrowserAgentClient`
      (repository-fixed pattern, strict match validation, no logging) and the
      `BrowserAutomation` protocol method
- [x] 1.2 Unit tests: found/not-found mapping, malformed and over-broad match
      refusals, request shape

## 2. Onboarding service

- [x] 2.1 Add `GeminiSignInOnboardingService` with the bounded process-local
      flow store (lazy expiry, terminal retention cap, secret dropping),
      `start_flow` over the existing Google client URL builder, one-shot
      `complete_flow` (exchange -> refresh required -> userinfo proof ->
      encrypted subject-keyed persistence)
- [x] 2.2 Integration tests over the real database: durable tokens under the
      subject key, idempotent rerun, duplicate-identity refusal, missing
      refresh and identity-proof failure writing nothing, cancellation and
      no-late-success, secret-free surfaces

## 3. Browser driver and screens

- [x] 3.1 Add the pure Google classifier + `GeminiFlow` state machine (email
      and password pages, combined form, chooser with confirmed tile only,
      TOTP vs email-verification vs undecidable codes, consent, authcode
      page, CAPTCHA, too-many)
- [x] 3.2 Add `GeminiSignInDriver` reusing heartbeat/ownership/no-late-success,
      post-focus host+input recheck, owner inbox for codes, terminal
      wrong-password halt, `/find` code handoff without logging
- [x] 3.3 Unit tests: classification table, state-machine transitions,
      driver happy path with the code handoff, foreign-page focus refusal,
      one-shot wrong password, chooser without a confirmed tile, inbox
      verification code, owner-wait park, lost flow, lost ownership

## 4. Worker and provider threading

- [x] 4.1 Add `gemini_worker` (`LocalGeminiSignInFlow` adapter with the
      in-memory completion handoff, onboarding link, builder) reusing
      `AttemptWorker`
- [x] 4.2 Thread `gemini` through the store (providers, required credentials,
      hint), importer, schemas pattern, supervisor hosts + dispatch, and the
      shared `OPTIONAL_TOTP_PROVIDERS` import metadata
- [x] 4.3 Unit tests: adapter success/no-late-success/terminal mapping/
      capacity/lost flow/rerun link, provider dispatch and browser hosts,
      import provider entries

## 5. OpenSpec and verification

- [x] 5.1 This change folder with delta requirements
- [x] 5.2 Targeted suites, ruff check/format, ty, strict OpenSpec validation
