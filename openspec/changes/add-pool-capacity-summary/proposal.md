## Why

The overview shows usage and forecasts, but operators need a quick view of how many accounts can serve traffic, their nominal capacity, and which accounts need credential or subscription attention.

## What Changes

- Add an aggregate pool summary to the dashboard overview snapshot and main panel.
- Show active and routing-status eligible account counts, nominal credits by quota window, and individual reauthentication and subscription expiry counts.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `frontend-architecture`: Show pool capacity and actionable account counts in the dashboard overview.

## Impact

Dashboard overview API and frontend only. Uses existing account and quota data; no migration or change to routing behavior.
