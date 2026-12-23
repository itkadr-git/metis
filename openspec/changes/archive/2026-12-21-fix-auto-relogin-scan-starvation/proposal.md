## Why

A production pool with 227 accounts repeatedly examined only the first 200 accounts in email order. The sole eligible auto-relogin record sat outside that prefix, so every scheduler tick left the durable sign-in queue empty.

## What Changes

- Advance a deterministic in-memory scan cursor across successive truncated ticks.
- Preserve the existing per-tick scan and enqueue bounds, deterministic ordering, secret-free reports, and enqueue-only ownership.
- Reset the cursor on scheduler restart; no persisted migration or new setting is needed.

## Capabilities

### Modified Capabilities

- `autologin-relogin`: bounded scans must reach accounts beyond the initial prefix on later ticks.
