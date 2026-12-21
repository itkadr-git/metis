## Why

A serving caller that already holds an authorized refresh result needs to persist it without overwriting a concurrent reimport, another rotation, or an operator pause.

## What Changes

- Add conditional encrypted credential rotation scoped to an active serving lease.
- Return the replacement lease only after the write commits, so later authentication rejection uses the new generation.

## Capabilities

### Modified Capabilities

- `account-providers`: guarded persistence of a successful credential rotation.
