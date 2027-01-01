# Proposal

## Why

A pool with 18 current sign-in requirements displayed four zeros when the internal planner was not used. A failed store read can also interrupt the whole dashboard generation. Operators need to distinguish unavailable details from a measured lack of credentials.

## What Changes

- Identify the source of missing sign-in measurements in the background overview and omit unmeasured counts.
- Explain unavailable and incomplete breakdowns beside the current routing counts. Keep independently measured console history separate.
- Preserve valid older snapshots and verify recovery on the next successful collection.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `autologin-relogin`: availability of planner and console counts in pool snapshots.
- `frontend-architecture`: localized pool fallback and compatibility with earlier counts.

## Impact

Dashboard overview collection, optional summary fields, the pool card, translations and getting-started guidance. No storage migration, connector calls or changes to sign-in execution.
