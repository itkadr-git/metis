# Proposal

## Why

After a Gemini catalog refresh rejected a grant or denied the project, the pilot account list reported only `not_synced`. An operator could not tell whether to check Google authorization or project permissions.

## What Changes

- Preserve the distinct causes of a current catalog denial in the pilot account summary and localized guidance.
- Group an authorization problem under sign-in and a project denial under source setup. Keep existing renewal and private client permissions independent.
- Cover denial, temporary failure and recovery with a local catalog and a warmed client key.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `account-providers`: distinguish a grant rejection from a project access denial on a saved Gemini account.

## Impact

Private pilot account list, its dashboard decoder, attention filters and operator guide. Uses existing observations. No migrations, additional provider traffic or permission changes.
