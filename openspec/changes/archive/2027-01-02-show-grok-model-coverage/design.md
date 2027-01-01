# Design

## Context

The picker shows only supported models. Account setup distinguishes failed attempts from successful observations, and a single-account preview has no view of the rest of the pool. Pausing the second of two test accounts reduced a fixed client's visible list from two to zero with three mappings saved and no sign-in alerts.

## Goals / Non-Goals

**Goals:** Identify public names missing confirmation across the selected Grok pool. Offer access to the relevant account controls.

**Non-Goals:** Test inference, diagnose individual API keys, change routing or start recovery automatically.

## Decisions

- Use the existing managed source resolver, streaming mapping eligibility and distinct confirmed upstream IDs, at the same instant as account counts. Compare upstream IDs but report only public aliases.
- Collect once per dashboard generation, alongside the pool counts. An optional list distinguishes no applicable source from successful measurement with zero gaps. No per-request analytics or upstream I/O.
- Apply the provider operator gate to each reader of the shared snapshot and guard cached data again in the UI. Link to the full Grok list because valid recovery may involve paused or otherwise healthy accounts.

## Risks / Trade-offs

- A snapshot can lag account edits. The next refresh reconciles the warning; the link opens current rows.
- Long public names and many gaps can crowd out metrics. Bound the list height and wrap names. Never add model counts to account counts.
