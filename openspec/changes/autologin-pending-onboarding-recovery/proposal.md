# Pending onboarding and stale-state recovery

## Why

Legacy migration can leave complete credentials in `onboarding=pending` with no queue entry. The reauthentication scheduler only maps `reauth_required` provider accounts, so those records never start. A separate stale `running` state can outlive its 180-second lease and disappear from `current_attempt`, leaving the browser and record stuck without recovery.

## What Changes

- Enqueue eligible primary pending records through the existing bounded scheduler tick and claim gates.
- Recover stale active states even when no fresh lease marker exists, using the same targeted browser cleanup and cancelled settlement.
- Preserve cooldown, failure, halt, single-active and queue deduplication rules.

## Capabilities

### Modified Capabilities

- `autologin-relogin`: primary pending scheduling and stale active-state recovery.

## Impact

Scheduler snapshots/planning, startup reconciliation, focused unit tests and OpenSpec. No credential or API schema changes.
