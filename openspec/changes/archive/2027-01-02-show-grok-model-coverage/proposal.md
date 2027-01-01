# Proposal

## Why

An assigned client can lose every Grok model while the pool reports zero accounts needing sign-in. Operators need the public names that have no supporting account and a way to inspect their accounts.

## What Changes

- Compare managed Grok mappings with successful inventories on current active grants during dashboard snapshot preparation.
- Show a count, public names and a link to the Grok account list to authorized operators.
- Keep this separate from account totals, per-key access and transient request availability.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `grok-model-source`: identify enabled models without pool-wide catalog support in the operator overview.

## Impact

Optional dashboard snapshot and API field, localized pool panel, tests and operator guide. Uses existing records, with no new settings, schema migrations or provider requests.
