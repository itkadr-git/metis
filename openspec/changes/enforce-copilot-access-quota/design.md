# Design

## Context

The official SDK supports rotating per-session GitHub token providers and `account.getQuota` with an explicit `gitHubToken`. The latter resolves quota for that user rather than the runtime's global authentication context. The `premium_interactions` snapshot exposes finite entitlement, remaining percentage and separate usage/overage permissions.

## Decisions

- Keep the existing database ownership check before every public operation and repeat it inside the asynchronous token callback. The callback reads the current row and decrypts only the current token.
- Perform one uncached `account.getQuota` call before create or resume. If the RPC fails, return `copilot_quota_unavailable` without session work; do not label that failure exhaustion.
- Evaluate `premium_interactions` when supplied. Unlimited entitlement is allowed. Finite exhaustion is refused when usage is disallowed or overage is allowed, so the adapter cannot spend through provider-enabled overage. Included usage explicitly allowed without overage remains permitted.
- A missing premium snapshot is unknown, not zero. Other quota buckets do not substitute for a premium-interactions verdict.
- Reauthentication may restore an account through the normal lifecycle; the next callback uses the newly stored token and never revives the previous ciphertext.

## Risks / Trade-offs

The quota RPC adds one runtime call per create and turn, but avoids restoring stale entitlement and makes paid-overage refusal explicit. Usage aggregation is a separate P04 slice and uses session metrics rather than treating quota readings as per-turn charges.
