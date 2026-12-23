## Decisions

The operator's source concurrency limit and the account lease have different scopes. Use the existing source admission and `SourceDispatch` budget lifecycle. At Grok opening, first apply the active state, current grant for managed mappings, expiry and cooldown checks, then choose the least recently served free account. Use a replica-local identity claim with a unique per-acquisition marker, analogous to the account-slot owner in Sub2API. No credential material is retained in the claim map. Selection and claim run synchronously relative to the event loop.

Keep the claim until the relay has closed, including the never-started body and the authorization state write. Claim only after the database session has exited so cancellation there cannot strand an unreturned lease. Direct transport closure must also close a partially consumed body: its generator can be paused at a yield, with the upstream already closed but its health verdict still pending. Use the existing single-flight close latch for concurrent closes. Delayed cleanup must not remove a later claim for the same identity. Other providers retain their existing selection policy. The single-worker guarantee follows the existing serving-pool scope; cross-replica coordination and cache affinity are separate work.

Before opening the Grok relay, use a fresh database read after egress resolution. Check the leased identity, credential generation, active state and expiry, including current model support for managed sources. Hold the claim through this check. Reject a changed grant or an unavailable store locally; the caller can submit a fresh request. Do not retry on a different identity inside the original dispatch.

## Verification

Hold one or two local requests open. Compete with a second key, another model and another HTTP format, then complete or cancel the held requests. Check actual provider call counts, scope, request rows, reservations and admission. Exercise cancellation, stale release, provider separation and health outcomes with a temporary store. Keep direct WebSocket guards and ordinary source admission covered.
