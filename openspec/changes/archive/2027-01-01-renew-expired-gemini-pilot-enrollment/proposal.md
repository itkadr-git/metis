# Proposal

## Why

The pilot identifies an expired Google grant but the only dashboard action starts a new enrollment. Even a verified sign-in then collides with the existing owner. The enrollment service already supports refreshing a specific grant.

## What Changes

- Offer a deliberate, owner-approved Google reconnect for one eligible expired Gemini row in a private pilot.
- Require fresh project, model and user consent; preserve the row identity, history and ordinary client policy. Keep new enrollment distinct.
- Explain outcomes in the operator's language and refresh the row after the attempt.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `account-providers`: expose the existing exact-generation renewal through a separately authorized pilot action.

## Impact

Private permit, dashboard account summary, sign-in flow, tests and guide. No migration or public inference changes.
