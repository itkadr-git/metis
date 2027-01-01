# Proposal

## Why

An active Grok account with previously confirmed models loses its catalog on access expiry even when the owner supplied a renewal credential. The server has an xAI refresh client but nothing calls it for this account.

## What Changes

- Use Auth Guardian to renew previously confirmed, expired active Grok grants on the elected server, independently of dashboard activity.
- Fence one bounded exchange per attempt, check identity and expiry, store rotation and refresh inventory before restoring eligibility.
- Keep device authorization, manual source configuration and API key assignment under operator control.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `grok-auth`: server-side renewal of a previously authorized expired Grok grant and the handoff to confirmed model discovery.

## Impact

xAI client, Grok catalog and account repositories, application background lifecycle, existing Auth Guardian help, tests and operator guide. Uses existing encrypted storage and leader election. No new endpoints or migration.
