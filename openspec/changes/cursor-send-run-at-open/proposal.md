# Proposal

## Why

The HTTP Cursor adapter opens a bidirectional stream with an empty body. The native client waits for response headers before returning that stream, while the runner can only send Run after it returns. A server that reads a request before sending headers would have to wait for the client that is waiting for it.

## What Changes

- Deliver the first framed Run as part of the native open after ownership and model checks. Keep context, KV, heartbeat and tool traffic on the same stream.
- Cover the actual initial upload order with a local TLS/HTTP2 peer and the packaged native worker. Exercise cancellation, arrival of early headers and single delivery of the Run.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `cursor-agent-v1`: require one owned initial Run before waiting for response headers on the HTTP Responses paths.

## Impact

Cursor HTTP serving and its runner. No new transport command, configuration, migration or client API.
