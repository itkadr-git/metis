# Proposal

## Why

The Russian dashboard hides Cursor under a Grok-only label. The dedicated import asks operators to invent a stable account key, so retrying the same user under another label can create two records and reusing a label can rotate the wrong account.

## What Changes

- Resolve the personal owner with Cursor's authenticated `GET /v1/me`, then use the existing single exchange and usage proof. Reject credentials without a personal owner.
- Accept a request with just `apiKey`. Resolve an existing verified owner before generating a stable internal key. Preserve the previous explicit-key request shape, but **BREAKING**: reject ambiguous or conflicting ownership rather than overwriting another owner's credentials.
- Make Cursor visible in the localized provider form and from the sign-in console. Distinguish personal-key import from automated password sign-in and from model availability. Leave other providers' queues alone.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `cursor-auth-usage`: bounded read-only verification of the user key's owner.
- `account-providers`: replace invented operator identity with validated owner binding and update the form contract.
- `autologin-console`: expose the specific Cursor method outside batch password import.

## Impact

Dashboard and admin-only API; reuses provider store identity fields, permissions and encryption. No schema or runtime dependency change. Interactive SDK authorization and account-specific model discovery/assignment are separate steps before live acceptance of the package.
