## Why

After the first upstream event the Images adapter has an open stream and an API-key reservation. When a client leaves during a header or body write, the body iterator may never start or may be suspended at a yield. Its cleanup must not depend on garbage collection. Non-streaming collection has a similar interruption window.

## What Changes

- Make downstream transport exit close each owned layer and hand off image usage once.
- Protect post-prime cancellation during JSON collection and repeated cancellation during cleanup.
- Exercise real request routing, account pressure, scoped reservations and blocked ASGI writes with a synthetic image provider.
- Log the public Images model on first persistence, including early cancellation, without relying on a secondary update keyed only by response ID. Show operators when a disconnect or upstream EOF leaves the result unconfirmed.

## Capabilities

### Modified Capabilities
- `images-api-compat`: termination ownership after priming and reporting unconfirmed outcomes.

## Impact

Images generation and editing through Responses and native image POSTs, request log persistence, the optional `imageOutcomeUnknown` dashboard field, localized operator guidance, and cancellation tests. No new settings or migrations.
