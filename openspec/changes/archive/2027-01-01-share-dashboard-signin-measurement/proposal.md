# Proposal

## Why

Generating the three overview ranges for 224 synthetic records read the same registry 678 times, all on the event loop. Real-time status can differ between tabs even within one published generation.

## What Changes

- Capture the current pool and its sign-in details once for all overview periods, including an unavailable measurement.
- Move the optional local file scan off the event loop, with a single registry view per collection and a fresh view each generation.
- Preserve period-specific activity, masking, connector behavior and automatic sign-in ownership.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `autologin-relogin`: one generation-scoped, bounded measurement for dashboard pool status.

## Impact

Dashboard service, background overview collector and local coverage reads. Existing API fields, storage format and sign-in actions are preserved.
