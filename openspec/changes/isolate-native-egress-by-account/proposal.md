## Why

The native HTTP helper pools reqwest clients without an account dimension. HTTP/2 multiplexing can therefore let one connection failure interrupt in-flight streams belonging to unrelated accounts.

## What Changes

- Carry an optional non-secret `client_scope` through the native request protocol.
- Partition the Rust HTTP client pool by that scope in addition to proxy and decoding policy.
- Supply the local Metis account ID on account-owned Responses requests and preserve legacy pooling for unscoped auxiliary calls.

## Capabilities

### Modified Capabilities

- `outbound-http-clients`: account-scoped native HTTP client pooling.

## Impact

Native Python/Rust protocol, account-owned Responses dispatch, protocol and integration regressions. No new setting and no routing-policy change.
