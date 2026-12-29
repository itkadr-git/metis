## Context

The project adapter already has a scoped conversation reference, a prepared native body, an exclusive lease, and a settlement gate. Its signed replay prefix currently includes the original Responses wrappers. Two requests that translate to the same effective declarations can therefore fail to continue. Cache diagnostics need to distinguish a changed wire order from changed schema values without relaxing replay validation.

## Goals / Non-Goals

Observe history and function declarations on the same completed exchange that owns the usage observation. Keep comparison state local, bounded and separate from any credential or signed replay authority. No provider session field, explicit cache creation, cross-account failover or public route.

## Decisions

- Use the exact ordered translated declaration group in the signed prefix. Do not canonicalize a signed transcript or reorder the request. The client can add or omit wrapper-only defaults when native declarations are identical.
- Build the history digest window from the native contents and full effective instructions. Reuse the thread window overlap predicate. Compare within the explicitly scoped conversation, so a short identical window can match but a generic short prefix cannot establish continuity. An unavailable window carries no overlap evidence.
- Compare wire and canonical declaration digests independently of history. Use the existing tool canonicalization rules for diagnostics only. Track a bounded last-success baseline, with expiry and a stale completion guard. Publish only after a completed, settled and reauthorized turn. Emit fixed categories with measured token counts only. Unmeasured counters stay unknown.

## Risks / Trade-offs

The retained window only shows local evidence of overlap. Changes in prefix, account or schema do not establish remote cache behavior. A restart, expiry or eviction loses the local baseline. Failed turns cannot make new input the control for the next turn. No schema or data migration is required.
