# Proposal

## Why

During a real scheduler pass on an isolated fixture, one expired Grok grant produced the same manual sign-in warning while being exchanged, waiting after HTTP 429 and finally rejected. Operators need the right action for each phase.

## What Changes

- Use one grant-aware decision for provider rows and dashboard totals. Expose active renewal and delayed retries separately from manual sign-in and model setup.
- Show a safe outcome and the earliest retry time when relevant, with localized links into exact account groups.
- Retain the existing setup vocabulary and hide catalog actions while authorization is missing or work is in progress.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `grok-auth`: expose bounded renewal progress and safe terminal reasons.
- `frontend-architecture`: apply the renewal exception to the pool sign-in count.
- `account-providers`: add separate progress filters outside the operator attention total.

## Impact

Grok account setup, snapshot aggregation, dashboard links, account filters and localized help. Uses existing catalog attempt storage and the current Guardian schedule.
