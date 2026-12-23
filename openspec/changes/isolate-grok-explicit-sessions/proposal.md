## Why

Grok account selection rotates independent turns even when the caller identifies a conversation. A client-supplied cache key also passes through directly to a shared subscription. A shared key or common instructions must not join different tenants' conversations.

## What Changes

- Separate a worker-local routing preference from the provider-facing prompt cache key for explicit Grok conversations.
- Keep the normal eligibility checks and use a temporary alternate when a preferred account is busy.
- Protect the cache identity from source overrides and prevent provider echoes from disclosing it.

## Impact

`model-source-routing`, Grok HTTP Responses and the optional selection context. No schema change. Stored state references keep their existing admission checks. Implicit history matching and tier-specific optimizations are separate work.
