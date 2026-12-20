## 1. Client handshake

- [x] 1.1 Add the deep-control login constants, `build_login_deep_control_url`,
      `extract_cursor_account_claims`, `poll_login_session` (bounded GET with
      404/429/2xx mapping and fixed rejection message) and generalize the
      bounded transport to GET
- [x] 1.2 Unit tests: URL shape (verifier never in URL), claims decode,
      pending/rate-limited/success/rejection/transport mappings, egress
      opt-in refusal

## 2. Onboarding service

- [x] 2.1 Add `CursorSignInOnboardingService` with the bounded process-local
      flow store (lazy expiry, terminal retention cap, secret dropping),
      one-poll-per-call outcomes, usage proof, and encrypted
      subject-keyed persistence
- [x] 2.2 Integration tests over the real database: durable tokens under the
      subject key, idempotent rerun, duplicate-identity refusal, usage-proof
      failure writing nothing, secret-free surfaces

## 3. Browser driver and screens

- [x] 3.1 Add the pure Cursor classifier + `CursorFlow` state machine (stable
      form facts, TOTP vs email-verification vs undecidable codes, approval,
      success, cookie banner, CAPTCHA, too-many)
- [x] 3.2 Add `CursorSignInDriver` reusing heartbeat/ownership/no-late-success,
      post-focus host+input recheck, owner inbox for codes, terminal
      wrong-password halt
- [x] 3.3 Unit tests: classification table, state-machine transitions,
      driver happy path, foreign-page focus refusal, one-shot wrong password,
      inbox verification code, owner-wait park, lost flow, lost ownership

## 4. Worker and provider threading

- [x] 4.1 Add `cursor_worker` (`LocalCursorSignInFlow` adapter, onboarding
      link, builder) reusing `AttemptWorker`
- [x] 4.2 Thread `cursor` through the store (providers, required credentials,
      hint), importer, schemas pattern, supervisor hosts + dispatch, and the
      shared `OPTIONAL_TOTP_PROVIDERS` import metadata
- [x] 4.3 Unit tests: worker success/no-late-success/terminal mapping/
      capacity/lost flow/rerun link, provider dispatch and browser hosts,
      import provider entries

## 5. OpenSpec and verification

- [x] 5.1 This change folder with delta requirements
- [x] 5.2 Targeted suites, ruff check/format, ty, strict OpenSpec validation
