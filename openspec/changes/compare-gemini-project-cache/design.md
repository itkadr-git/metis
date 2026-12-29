## Context

The permanent report grain has account, key, model, User-Agent and conversation dimensions. Model-source logs have a null Codex account. The selected Gemini project and local session are known at admission, while generic client headers may be absent or reused across projects. The provider's generateContent contract has no confirmed session identifier. Provider cache data comes from usage metadata alone.

## Goals / Non-Goals

Identify internal Gemini conversations reliably and compare two explicit, independent sources on controlled requests. Keep scope separate from actual lease selection. No public endpoint, change in routing, new paid cache creation, cross-provider affinity, or replacement of permanent summaries.

## Decisions

- Generate a versioned opaque conversation reference from the validated session, key and access scope, project source and exact public/native model pair. Keep it independent of the selected account. Store this local reference instead of replaying arbitrary downstream conversation headers. Use the existing protected provider route reference for the actual validated owner. No raw session or project in logs.
- Reuse the normal-traffic and measured-cache SQL clauses. One indexed, bounded analysis reads retained request logs for the two sources, same key, exact public model and half-open UTC window. Count explicit zero and missing separately. Report the individual per-project results in the caller's order, even for empty samples. Distinguish the raw comparison from permanent aggregates. The caller supplies controlled continuations using a dedicated key/window; production traffic alone does not establish matching inputs.
- Preserve the standard report's folded counts and scoped conversation cardinality after raw retention. The diagnostic has no fallback to another project, a global total or an ambiguous folded bucket.

## Risks / Trade-offs

Historic log rows with no scoped identity or local account reference cannot provide this attribution. The comparison covers retained rows only. A successful provider observation can differ between identical requests. These metrics neither prove a cache reset nor measure connection reuse.
