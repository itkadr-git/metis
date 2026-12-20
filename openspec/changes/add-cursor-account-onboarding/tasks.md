## 1. Workflow

- [x] 1.1 Add `CursorAccountOnboardingService`: fail-fast blank-input
  checks, one `exchange_user_api_key` call, one
  `fetch_current_period_usage` proof, then persistence through
  `ProviderAccountOnboardingService` with `refresh_token=None` and
  `identity_subject=None` under the operator-supplied account key.
- [x] 1.2 Project the fetched usage onto numeric-safe facts only (cycle
  bounds, plan amounts/percents, spend-limit amounts, `enabled`), dropping
  upstream text and raw payload data.

## 2. HTTP surface

- [x] 2.1 Add `POST /api/provider-accounts/cursor/onboard` behind the
  dashboard session, admin access, and write access; map client failures to
  the safe upstream envelope and framework refusals through the existing
  mapping.
- [x] 2.2 Add the request/response schemas: `apiKey` + `accountKey` in,
  stored view + lifecycle facts + safe usage view out; no credential field
  on any response schema.
- [x] 2.3 Write one `cursor_provider_account_onboarded` audit event per
  completed onboarding with provider/account-key/created/previous-state
  details only.

## 3. Tests

- [x] 3.1 Unit: exchange-once and proof-once semantics with egress opt-in,
  refresh-free persistence (NULL column, decrypts as absent), no invented
  identity subject, numeric-safe usage projection without upstream text,
  failure atomicity (exchange/usage), blank-input refusal before upstream
  calls, reimport, banned refusal.
- [x] 3.2 Integration: route success (body, store ciphertext columns,
  audit details), exchange/usage failure envelopes with no write and no
  audit, validation envelope, reimport outcomes, banned-refusal conflict,
  admin/write gates, and leakage assertions over bodies, logs, and audit.

## 4. Verification

- [x] 4.1 Run the focused unit and integration suites against an isolated
  throwaway database; ruff check/format; `ty check`.
- [x] 4.2 Validate the change and the canonical `account-providers` spec in
  OpenSpec strict mode.

## 5. Dashboard UI

- [x] 5.1 Narrow the add form to the account key plus a write-only Cursor
  user API key when Cursor is selected; keep the generic token form and the
  generic onboarding route for every other provider.
- [x] 5.2 Submit the Cursor path to `POST /api/provider-accounts/cursor/onboard`
  with `accountKey` + `apiKey` only; clear the API key after success and on
  close; keep the masked value for retry after a failure without echoing it.
- [x] 5.3 Render the response's safe usage summary (billing-cycle bounds,
  included and remaining amounts, total percent, enabled flag) with no
  upstream text; translate the new strings across en, ru, ja, ko, zh-CN.
- [x] 5.4 Focused dialog-path tests: Cursor create through the real section
  flow, secret clearing, wrong-provider regression onto the generic route,
  failure without API-key leakage, usage rendering without upstream text.
- [x] 5.5 Frontend typecheck, lint, focused suites with
  `NODE_ENV=development`, and a build into a temporary outDir.
