# Proposal

## Why

The overview counts only explicit reauthentication flags. After an active Grok grant expires, the last catalog check can still say configured while the account page requires a new sign-in and the model is unavailable.

## What Changes

- Count a locally active Grok account with a known elapsed access deadline in the existing reauthentication counter.
- Preserve lifecycle and catalog rejections, count each account once and leave unrelated providers and paused accounts alone.

## Capabilities

### Modified Capabilities

- `frontend-architecture`: align the pool attention count with the account page at expiry.

## Impact

Dashboard query, overview regression scenarios and operator guidance. No new settings, API fields, writes or automatic login attempts.
