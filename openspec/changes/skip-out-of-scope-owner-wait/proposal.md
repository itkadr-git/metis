# Proposal

## Why

A Codex session with an owner outside the client's explicit account assignment spent 75.57 seconds in the HTTP test, including 37 capacity waits. Freeing the owner's stream slots cannot grant the key permission to use that account. The same selection error also covers recoverable load, for which waiting is useful.

## What Changes

- Return the existing hard-affinity failure immediately when a resolved owner is outside the request's explicit account IDs.
- Preserve the original mapping, retry exclusions, temporary recovery for permitted accounts, soft cache locality, and existing public errors.
- Cover restricted and permitted clients on the affected transports.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `sticky-session-operations`: distinguish a fixed account assignment conflict from a recoverable hard-owner capacity failure.

## Impact

Sticky selection and its shared recovery policy for HTTP Responses, the HTTP bridge and direct WebSocket. No storage or client schema changes.
