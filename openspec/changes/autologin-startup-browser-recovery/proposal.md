# Autologin startup browser recovery

## Why

A Metis container replacement can leave the previous attempt's browser running while the new supervisor has no in-process worker for the durable active attempt. The stale browser retains the profile and the active marker blocks the queue, requiring manual container cleanup during a live Grok recovery.

## What Changes

- On startup, reconcile only the durable active attempt before starting the scheduler.
- Remove only stale containers matching that record and the Metis owner label, then finish the attempt as cancelled without consuming a failure.
- Keep the attempt active and block new starts if Docker cleanup fails.
- Leave unrelated browsers and attempts without a durable active marker untouched.

## Capabilities

### Modified Capabilities

- `autologin-relogin`: startup ownership recovery for stale browser containers.

## Impact

Supervisor startup, Chromium factory cleanup, focused unit tests and OpenSpec. No credential, API or queue-contract changes.
