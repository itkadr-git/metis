# Tasks

## 1. Service

- [x] Add `app/modules/account_providers/onboarding.py` with the typed
      import payload (repr-safe token fields, fail-fast validation), the
      safe onboarding error family, the lifecycle resolution through the
      declared transition graph, per-provider identity-subject uniqueness,
      and the idempotent onboard path over `ProviderAccountRepository`.

## 2. Tests

- [x] Add `tests/unit/test_account_provider_onboarding.py` on an isolated
      real database per test covering: first import landing one active
      record mapped to the domain, optional id token, in-place reimport
      with rotated and with identical credentials, `reauth_required`
      recovery to `active`, `active`/`paused` state preservation,
      `banned`/`retired` refusal with an untouched row, duplicate-subject
      refusal plus own-key and subjectless imports, cross-provider
      subject independence, unknown-provider and scoped-registry
      rejection, payload validation, and plaintext-free payload, result,
      error, and storage surfaces.

## 3. Verification

- [x] `ruff check` and `ruff format --check` clean on the touched files.
- [x] `ty check` clean.
- [x] Onboarding and provider-account-repository unit suites pass.
- [x] Strict OpenSpec validation for the change and the specs tree.
