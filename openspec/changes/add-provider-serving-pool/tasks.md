## 1. Serving pool module

- [x] 1.1 Add `app/modules/account_providers/serving.py` with
      `ProviderServingPool`, `ServingLease` and `ServingFailureKind`
- [x] 1.2 ACTIVE-only selection per provider with least-recently-served
      rotation, selection ordinal and account-key fallback under an injected
      `Clock`
- [x] 1.3 Bounded per-account cooldowns (weighted base, backoff, cap,
      clock-driven expiry) for transient/rate/quota failures
- [x] 1.4 No-penalty `report_success` and `release`; no penalty on
      disconnect/idle ends; no pool error renders credentials

## 2. Conditional repository transition

- [x] 2.1 Add `mark_reauth_required_if_unchanged` conditional UPDATE with
      expected ciphertext and optional last-refresh guards
- [x] 2.2 Prove no plaintext input, no re-encryption, no credential material
      in errors, and `False` leaves the stored row untouched

## 3. Tests

- [x] 3.1 `tests/unit/test_account_provider_serving.py` on an isolated
      real (file-backed) SQLite database
- [x] 3.2 Cover active-only selection, fairness and determinism, cooldown
      expiry and bounds, provider isolation, success/release no-penalty
- [x] 3.3 Cover conditional writes: wrong ciphertext, missing row, unknown
      provider, last-refresh guard, stale reimport and operator pause/ban
      protection
- [x] 3.4 Cover plaintext/ciphertext absence on storage, lease rendering,
      error messages and captured logs
- [x] 3.5 Re-run provider repository, onboarding and domain suites green

## 4. OpenSpec and validation

- [x] 4.1 Delta requirements plus canonical `account-providers` sync stating
      the replica-local first increment and the routing exclusion
- [x] 4.2 `ruff check` and `ruff format --check` on touched files
- [x] 4.3 `ty` clean on the touched modules
- [x] 4.4 `openspec validate add-provider-serving-pool --strict` and
      `openspec validate --specs` pass
