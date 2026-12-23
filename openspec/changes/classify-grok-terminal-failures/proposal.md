## Why

The Grok adapter redacts failure frames before publishing them. A structured rate limit, quota, revoked credential or server failure inside an HTTP 200 stream is consequently treated as an ordinary refusal. A public attempt can also update account health before releasing its client reservation.

## What Changes

- Classify trusted, structured signals on the first failure terminal and share the fixed public mapping between JSON, SSE, the request log and health settlement.
- Keep application refusals, malformed details and locally rejected tool events neutral. Preserve actual upstream HTTP status and observed counts.
- Apply failure health after the public dispatch has handled the key reservation. Release a client cancellation without demoting the account.

## Capabilities

### Modified Capabilities
- `model-source-routing`: Grok failure handling and settlement boundaries.

## Impact

Grok HTTP Responses and the existing per-attempt lifecycle. No schema or configuration changes.
