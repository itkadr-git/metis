## Why

Account probes are rejected upstream because their output budget is below the provider minimum. Imported and reactivated accounts also wait for the periodic model-discovery cycle, and operators cannot explicitly verify OAuth refresh-token rotation.

## What Changes

- Use the provider-supported minimum output budget for account probe requests.
- Wake the existing leader-gated model refresh scheduler after account import and reactivation, coalescing repeated wake-ups.
- Add an authenticated admin write endpoint that forces the existing OAuth refresh path for one account without exposing token material.

## Capabilities

### New Capabilities

- `account-credential-refresh`: Explicit, authorized OAuth refresh and rotation without credential disclosure.

### Modified Capabilities

- `account-import`: Successful account import requests immediate model discovery.
- `scheduler-coordination`: Model refresh wake-ups preserve leader election and coalesce concurrent requests.

## Impact

Accounts API, account service, model refresh scheduler, focused backend tests, and the deployed image. No database migration or new runtime setting.
