# Proposal

## Why

The pilot can save a Gemini model, but the account list has no way to distinguish a saved source from enrollment alone. A lost confirmation reply leaves the administrator unable to verify the result after closing the dialog.

## What Changes

- Resolve the current project mapping for an authorized, verified pilot account when the account list is read.
- Show a scoped summary in the dashboard and refresh it after a submitted confirmation, including ambiguous delivery.
- Keep client assignment and generation separate from this read-only diagnostic.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `account-providers`: expose current pilot setup state to its approved administrator on the matching account row.

## Impact

Provider account list service, response, dashboard, translations, tests and operator guide. No schema migration, new credentials or provider requests.
