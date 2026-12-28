# Proposal

## Why

The existing round-trip test supplies an additional user message after a function result. When a client instead returns the result as its last input item, Metis moves the earlier user request past its call and result. This can change what the next run sees as the latest instruction.

## What Changes

- Preserve the chronology of a full Responses transcript ending in a caller tool result, including the user request that led to the call.
- Verify instructions, call arguments, result delivery, rejection of malformed results, isolation and cancellation through the HTTP routes with a local Agent v1 peer.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `cursor-agent-v1`: define stateless history and action selection on the two HTTP Responses routes.

## Impact

Cursor input projection, test coverage and client guidance. Use the existing transport, verified account policy and usage settlement. No automatic upstream retries or external acceptance calls.
