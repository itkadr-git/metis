## Why

Catalog setup confirms a Grok account's models but does not confirm that an assigned client key can use a particular account and model for inference. Operators need one explicit end-to-end account check.

## What Changes

- Add a confirmed dashboard admin/write probe using the existing Grok serving stream.
- Return a credential-safe outcome and the account's stored billing observation, when present.

## Capabilities

### Modified Capabilities

- `grok-model-source`: operator-initiated probe pinned to the selected account's grant.

## Impact

Provider-account API, the Grok access dialog and Grok lease selection. No database schema change.
