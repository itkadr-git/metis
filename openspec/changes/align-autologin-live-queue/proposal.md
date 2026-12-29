# Proposal

## Why

With 224 local records the queue exposed only 222 in its category filters. A sign-in waiting for the owner without a controllable screen appeared as an extra alert and offered pool removal while the overview correctly counted an active attempt.

## What Changes

- Expose the local store's live attempt signal separately from browser availability. Use it for queue counts and to protect active email waits.
- Include idle records in the filter partition. Keep the detail card and its controls on a visible row, defaulting to current work ahead of an old selection.
- Distinguish the pool's current email holds from all historical sign-in records in the summary.

## Capabilities

### New Capabilities

### Modified Capabilities

- `autologin-console`: account for every visible record and distinguish in-flight work from an available screen.

## Impact

Additive local dashboard response field, sign-in queue UI and translations. The existing overview, scheduler, access policy, storage, and provider integrations require no changes.
