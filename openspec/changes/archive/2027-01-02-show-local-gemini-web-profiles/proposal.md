## Why

The Metis import writes local Gemini Web records, but Accounts currently reads only the provider account list. An administrator with imported profiles can see an empty Gemini view and cannot inspect the result of the transfer.

## What Changes

- Display local Gemini Web profiles in Accounts → Gemini with original numbers, email, import time and an explicit unverified sign-in status.
- Keep web counts distinct from saved API accounts and availability. Search by number or address, page through results, and reload the local list independently.
- Guard the view with the existing administrator read permissions and discard stale data when access changes.

## Capabilities

### New Capabilities

### Modified Capabilities

- `provider-inventory-review`: describe the administrator's local Web inventory view, empty and failure states and access boundaries.

## Impact

Accounts frontend, five locales, test handlers and operator guide. Uses the existing read-only endpoint and the current application dependencies. No changes to the store or provider traffic.
