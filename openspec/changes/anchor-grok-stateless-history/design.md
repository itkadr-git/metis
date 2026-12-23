## Decisions

Explicit signal priority and the existing explicit cache key encoding stay stable. For implicit conversations, first require a tenant and a bounded input window carrying a prior model turn and user or tool-result content. Scope item digests with the effective key, permissions, source and exact public and mapped models plus full instructions. Use the existing ThreadAnchorIndex and item limits in a separate worker-local index. A Grok lookup needs a unique overlap: four contiguous items from the stored tail consumed at the incoming head, or a full identical window. A miss or ambiguous match gets a separate random identifier. Only the scoped routing digest and cache UUID are derived from that identifier. Cache identity remains independent of account preference.

After an accepted dispatch, use SourceDispatch's single terminal result to publish the pending window. Compare against the exact anchor observed before the request. A late answer cannot replace a newer window or restore one that expired or was evicted. A failed or cancelled dispatch never commits its pending update. Keep logs limited to fixed outcome names; a history match measures locality, not billed cached tokens.

## Verification

Use both public HTTP routes with the local relay. Cover appending, trimming, summarization, unrelated branches, scope changes, explicit precedence, concurrent success, failure and cancellation. Exercise TTL with an injected clock. Check Codex derivation and source settlement independently.
