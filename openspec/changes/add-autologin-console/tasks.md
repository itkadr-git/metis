## 1. Secure connector adapter

- [x] 1.1 Configure connector base URL and server-side bearer token through `AUTOLOGIN_API_BASE_URL` and either `AUTOLOGIN_API_TOKEN` or read-only `AUTOLOGIN_API_TOKEN_FILE`, without expanding the global Settings ratchet.
- [x] 1.2 Expose only bounded, authenticated dashboard routes for list, import, screen, retry, cancel, phone, and SMS operations.
- [x] 1.3 Sanitize connector responses and errors; never return connector tokens, passwords, TOTP secrets, or auth files.

## 2. Autologin page

- [x] 2.1 Add lazy `/autologin` route and advanced-navigation item.
- [x] 2.2 Implement batch import with three custom separators and optional persistent profiles.
- [x] 2.3 Implement queue/account states, current browser screen, phone/SMS, retry, and cancel.
- [x] 2.4 Add English and Russian translations.

## 3. Connector profile policy

- [x] 3.1 Accept `keep_profiles` during import and place `.keep-profile` before enqueueing.
- [x] 3.2 Preserve default cleanup after success and profiles after failure, CAPTCHA, or parked state.

## 4. Verification

- [x] 4.1 Test adapter authorization, errors, payload bounds, and secret redaction.
- [x] 4.2 Test page rendering, import separators, and account actions.
- [x] 4.3 Run backend/frontend suites, type checks, builds, and OpenSpec validation.
- [x] 4.4 Verify the deployed page at desktop and mobile widths, including errors and state restoration.
- [x] 4.5 Verify adding cdkfast links with an empty account batch through the dedicated action and live API.
- [x] 4.6 Verify confirmed deletion of the selected direct sign-in account.
- [x] 4.7 Open the existing autologin console from the Accounts add-account chooser and remove its separate navigation entry.
- [x] 4.8 Verify the chooser path, legacy URL redirect, dialog scrolling, and account-list refresh after closing.

## 5. Internal Metis backend

- [x] 5.1 Port batch parsing and TOTP without connector or filesystem globals.
- [x] 5.2 Add the isolated registry, encrypted credentials, non-secret state, and durable queue below the Metis data directory.
- [x] 5.3 Import completed OAuth payloads through the existing Accounts service and retain retryable non-secret onboarding markers.
- [x] 5.4 Add the opt-in internal list/import/delete API adapter with explicit unavailable browser/SMS actions.
- [x] 5.5 Add atomic single-slot browser attempt ownership, stale-completion rejection, and credential readiness checks.
- [x] 5.6 Add the shared browser supervisor and wire retry/cancel/screen/input/reload/back with isolated fakes.
- [x] 5.7 Add attempt-scoped device OAuth with cancellation and nested AuthFile output.
- [x] 5.8 Add the unified attempt worker with owned OAuth polling and Accounts onboarding.
- [x] 5.9 Port the real Chromium lifecycle and screen flow; pass isolated live Docker acceptance.
- [x] 5.10 Connect the SMS provider autopilot to the internal driver.
- [x] 5.11 Add the offline existing-state migration helper (`app/modules/autologin/migration.py`): secret-free preview, stable pinned legacy-to-store numbers without reuse, encrypted credentials, queue/onboarding markers, safe handling of existing records, and read-only legacy access, with synthetic-fixture unit tests.
- [ ] 5.12 Rehearse the migration against a restored legacy snapshot and prove a real new account enters only the current Metis database.
