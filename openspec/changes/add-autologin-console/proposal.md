## Why

Operators need to import batches with different separators and control the existing browser sign-in queue from the codex-lb dashboard. The existing connector must remain the sole owner of browser automation and credentials.

## What Changes

- Add an authenticated server-side adapter for the existing chatgpt-pool autologin API.
- Add a lazy-loaded `/autologin` dashboard page with batch import, queue/account state, browser screenshot, phone/SMS, cancellation, and retry controls.
- Allow operators to choose record, email/password, and password/TOTP separators per batch.
- Allow an imported batch to explicitly retain browser profiles; the default remains temporary-profile cleanup after success.

## Capabilities

### New Capabilities

- `autologin-console`: Secure dashboard control of the existing connector and its sign-in queue.

### Modified Capabilities

- `frontend-architecture`: Add a lazy route and advanced-navigation entry for autologin.

## Impact

New autologin backend module and frontend feature, navigation, English and Russian resources, connector import flag, tests, and deployment configuration. The connector API token is server-side only.
