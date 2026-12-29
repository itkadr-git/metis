# Design

## Context

`GeminiProjectSource.discover` returns mapping declarations. `supports_vision` authorizes image input but proves nothing about its interpretation. The existing project exchange already validates inline media, the selected owner, key and source, and controls settlement and response publication.

## Goals / Non-Goals

Verify reading through one explicit operator check and share that evidence with ordinary project admission. Keep generation, edit and partial image output independent and unavailable in this text-output adapter. Public discovery, buttons and external acceptance remain subject to release scope.

## Decisions

- Use a fresh synthetic PNG and request only the visible label, with bounded output. No expected text in the prompt, no client media, no arbitrary check payload. Use regular Gemini dispatch, including project approval, accounting, cooldowns and revocation checks. Classify this traffic as a warmup so normal request reports and prefix comparisons exclude it.
- Separate the stored declaration from the effective catalog. Use an expiring bounded in-memory record scoped to owner generation, current catalog observation, key/access, source and public/native model. A pending attempt replaces prior confidence; a superseded completion cannot publish. Revalidate when the exchange completes. A completed wrong answer still consumes reported usage.
- Gate ordinary image requests at the internal project entry before reservation and during authorization checks. Protocol-only tests keep their direct transport seam. Denials are safe codes; no diagnostic persists media, prompts, arbitrary answers or credentials.

## Risks / Trade-offs

A replica restart or successful catalog refresh requires another explicit check. A correct short label is one capability observation, not a model quality score. No automatic probe or silent billable retry. Revert without a schema change.
