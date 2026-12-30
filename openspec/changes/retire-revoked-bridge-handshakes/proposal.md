# Proposal

## Why

A Responses WebSocket handshake can carry an explicit upstream `token_revoked` rejection inside a 502 envelope. The HTTP bridge tests only the outer status for authentication recovery, so repeated first turns can keep selecting a rejected credential.

## What Changes

- Recognize definitive access-token rejections during bridge connection setup, including refresh-warning accounts.
- Exclude the rejected account from eligible replacement attempts and preserve hard ownership, lease cleanup and reservation ordering.
- Cover initial connections and reconnections with synthetic provider responses and document the operator-visible distinction between a refresh warning and rejected access.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `account-routing`: handle confirmed access rejection before the first upstream frame.

## Impact

HTTP bridge selection, connection-error classification and routing regression tests. No schema or configuration changes.
