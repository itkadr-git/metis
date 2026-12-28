# Design

## Context

The normalized Responses request carries function call IDs, names and argument strings. Gemini attaches its opaque signature to an individual model part, sometimes only to the first of several parallel calls. The client can finish the calls in any order. The existing grant identity includes the Google project and credential generation.

## Goals / Non-Goals

**Goals:** Preserve the original signed step across Responses serialization, parallel tools and sequential continuations. Reject unsupported histories before transport.

**Non-Goals:** Google authorization, provider selection, account activation, upstream network I/O, automatic tool execution and new dashboard surfaces. This change targets the signed function-call subset; rendering final text, input media and collecting incremental provider events belong to separate adapter steps.

## Decisions

- Translate only a complete successful candidate. Keep a worker-local, immutable snapshot of the original model parts behind freshly issued Responses call IDs. Never use a client-supplied signature or replace a missing one. Accept visible text alongside calls, preserving its original part boundaries, and reject unsupported parts.
- Bind the record to the exact serving grant and project, effective client key and assignments, source, public and upstream model, explicit conversation, instructions and preceding normalized contents. Compare the echoed calls to the issued batch. Allow missing output item metadata, but never let client fields override a native part. Link results by exact call ID and emit one ordered result group. Restore earlier groups in sequence for multi-step tools.
- Stage the projection separately from publication. Successful settlement can commit it once under the original scope. Bound the evidence by size, count and time. Expiry starts at projection. Reject a late completion after reset or loss of a required prior step; evict unrelated steps first when publishing. Retain the native step, not prior user prompts, tool results or credentials. Losing a binding causes an explicit refusal; no speculative cross-worker lookup or replacement.

## Risks / Trade-offs

The strict full-history contract requires clients to preserve the issued IDs and arguments. Expiry, eviction, worker loss, or a changed grant requires a fresh conversation. The typed scope assumes prior authentication and authorization by the caller. Publishing this translator does not register a provider under the isolated release policy.
