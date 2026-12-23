# Tasks

## 1. Surface

- [x] Add `app/modules/account_providers/schemas.py` with the credential-
      free response models (view, list, onboard outcome, delete outcome)
      and the bounded onboard request model whose token fields are
      write-only inputs.
- [x] Add `app/modules/account_providers/api.py` with the
      `/api/provider-accounts` router: admin-gated list with an optional
      provider filter, onboard/import behind admin + write, and the
      explicit idempotent delete behind admin + write, with the framework
      error to dashboard-envelope mapping.
- [x] Register the router in `app/main.py` behind
      `accounts_api.require_preset_admin` (registration only).

## 2. Tests

- [x] Add `tests/integration/test_provider_accounts_api.py` on the real
      route product path covering: empty list, onboard create with
      metadata and timestamps, provider filter including cross-provider
      independence for a shared account key and subject, in-place reimport
      with rotated credentials, `paused` preservation over a reimport,
      `banned` refusal with an untouched row, explicit idempotent
      provider-scoped delete, unknown provider on all three routes,
      duplicate identity subject conflict plus own-key and subjectless
      imports, blank credential/identity refusals, admin and write denial
      without writes or audit rows, audit events with identity-only
      details, and the plaintext/ciphertext leakage sweep over responses,
      logs, stored columns, and audit rows.

## 3. OpenSpec

- [x] Delta requirements under
      `openspec/changes/add-provider-account-api/specs/account-providers/`.
- [x] Sync the surface requirements into the canonical
      `openspec/specs/account-providers/spec.md`.

## 4. Verification

- [x] `ruff format` and `ruff check` clean on the touched files.
- [x] `ty check` clean.
- [x] Focused integration suite passes on a throwaway SQLite database
      (`CODEX_LB_TEST_DATABASE_URL`), plus the dashboard route permission
      matrix regression.
- [x] Strict OpenSpec validation for the change and the specs tree.

## 5. Dashboard surface

- [x] Add the provider-accounts frontend feature and mount it on Accounts.
- [x] Add provider filtering, write-only onboarding and confirmed deletion.
- [x] Cover loading, errors, empty state, filtering, secret clearing, permissions and narrow layout.
- [x] Add locale keys across en/ru/ja/ko/zh-CN and sync dashboard requirements.

## 6. Lifecycle state surface

- [x] Add the state-only repository write
      (`ProviderAccountRepository.set_state`) with commit/refresh,
      same-state idempotence, and safe graph errors.
- [x] Add `POST /api/provider-accounts/{provider}/{account_key}/state`
      behind admin + write access with the credential-free state request
      and response schemas and the `provider_account_state_changed` audit
      event carrying identity, previous state, and target state only.
- [x] Cover the route on the real HTTP path: the pause/resume round trip,
      same-state idempotence, reauth and terminal graph constraints,
      missing and unknown identities, admin and write denial without
      writes or audit rows, and the token/ciphertext/audit leakage sweep.
- [x] Extend the delta requirements and sync the canonical
      `account-providers` spec with the lifecycle contract.
- [x] Add per-row pause/resume UI with write gating, busy state, safe errors,
      five locales and focused component tests.
- [x] Add a credential-free activation list route with provider/account filters
      and route-level independence coverage.
- [x] Render grouped Antigravity account/promo badges with loading, safe error,
      non-Antigravity isolation and mutation-refresh tests.
