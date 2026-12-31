# Proposal

## Why

Catalog requests fail in the default client factory. Quota RPCs access a disconnected client, so an eligible owner cannot create or continue a session. The old test client accepts arbitrary options and exposes RPCs immediately.

## What Changes

Use the installed SDK's typed authentication options, explicitly start the client before RPC access, and close each constructed client on all paths. Return safe operation errors without masking authorization or replaying a model request.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `copilot-session-v1`: enforce client startup, authentication isolation and failure handling on the default SDK path.

## Impact

Owner-scoped Copilot HTTP operations, integration tests and operator documentation. No schema migration.
