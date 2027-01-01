# Design

## Context

The existing isolation diagnostic deliberately varies accounts with identical tools and input. Codex affinity and shape hashes deliberately ignore mapping order. Changing those hashes or adding a tool fingerprint to ordinary logs would conflate diagnostics with routing and increase exposure of client metadata.

## Goals / Non-Goals

Compare field order and content through the existing routed Codex probe using synthetic input. Keep all samples scoped to this run. The small comparison is an observation, not a rollout verdict or a source of production traffic statistics.

## Decisions

Extend the existing plan with `toolComparison` (totalCalls, estimatedTotalInputTokens, comparisonsPerSeries). Use a separate POST `/api/diagnostics/cache-isolation-probe/tool-comparison` with strict `confirm`, `expectedAccountId` and `expectedModel`. Recheck the plan, reserve the same three-runs-per-hour budget, and hold the shared replica lock. Check the original account before each call. Exclude synthetic content from the archive and upstream tracing in this task only.

Use two independent runs of four calls with a fresh prefix per round. Each starts with the same inert function schema. Compare the next three declarations against that successful baseline using ToolFingerprints and alternate the order to balance position effects. The exact repeat, a reversal of nested field order and a change to the same field value share all other settings. Omit the baseline from the sample and compute a weighted ratio from valid completed responses only. Stop on failure and retain earlier measurements.

## Risks / Trade-offs

Cache population, scheduling and remote implementation can vary. A two-sample series is descriptive. A stale selection needs a new confirmation. Keep ordinary logs and cross-account metrics independent. Tests use synthetic responses and a loopback-only browser with no upstream account access.
