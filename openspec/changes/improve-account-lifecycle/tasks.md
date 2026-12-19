## 1. Probe compatibility

- [x] 1.1 Send at least 16 `max_output_tokens` in account probe requests.
- [x] 1.2 Add regression coverage through the account probe product path.

## 2. Immediate model discovery

- [x] 2.1 Add a coalescing wake-up to the existing model refresh scheduler.
- [x] 2.2 Wake the scheduler after successful import and reactivation.
- [x] 2.3 Test import, reactivation, repeated wake-ups, shutdown, and leader gating.

## 3. Explicit OAuth refresh

- [x] 3.1 Add `POST /api/accounts/{account_id}/refresh` with admin dashboard write authorization.
- [x] 3.2 Force the existing `AuthManager.ensure_fresh(force=True)` path and return non-secret metadata only.
- [x] 3.3 Test success, missing account, refresh failure, and authorization.

## 4. Verification

- [x] 4.1 Run focused and full backend tests, lint, and type checks.
- [x] 4.2 Validate OpenSpec.
- [x] 4.3 Verify probe, model discovery, and refresh rotation on the deployed test account.
