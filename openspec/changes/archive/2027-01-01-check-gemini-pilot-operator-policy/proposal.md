# Proposal

## Why

A valid permit and an active local password administrator can pass the private Gemini launcher even when the dashboard's emergency-only policy refuses that operator. The operator discovers the mismatch after starting the service.

## What Changes

- Add a local `preflight` action and use its checks before serving the private pilot.
- Check the named administrator against the isolated store's active local login policy. Give a bounded diagnostic for incompatible launch settings, storage or administrator eligibility.
- Keep `check` limited to validating the permit and keep the ordinary server's release boundary.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `account-providers`: local readiness for private Gemini enrollment.

## Impact

Private pilot launcher, tests and operator instructions. No new routes, external calls, schema migration or permission edits.
