## Why

The Responses client can replay a provider-issued opaque reasoning item in the next request. Fair rotation or a temporary spillover can otherwise send that item to a different account. Some references to remote objects also reach the stateless Grok branch without a supported owner lookup.

## What Changes

- Separate ownership of opaque reasoning state from soft account affinity and the provider cache key.
- Require a previously successful in-scope issuance on the worker, reject unverified state, and select only the original eligible grant.
- Reject unsupported hosted references before source admission while preserving ordinary function tools and inline content.

## Impact

`model-source-routing`, Grok HTTP Responses, the optional provider selection constraint and settlement. No new credential storage or schema changes.
