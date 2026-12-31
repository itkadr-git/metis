# Design

## Context

Halt is a retry gate, not a diagnosis. The local sign-in view can still report a past onboarding success for a stopped attempt. Some imports retained halt without a reason. The scheduler and the one-to-one console links answer different questions; live email waits can also be pending.

## Goals / Non-Goals

Identify the current pool work and the last sign-in outcome. Give operators deliberate selection, confirmation and independent results. No automatic removal, browser changes, login retries, cleanup of historical records or changes to credentials for unselected accounts.

## Decisions

- Count one allowlisted code for each scheduler stop, including ambiguous matches, at the existing gate. Add optional `autologinStoppedReasons` counts to overview and a `stopReason` code to stopped local console rows with `poolStatus` only for uniquely linked records. Do not copy untrusted connector status or send identities in the aggregate. Use the same reason vocabulary for rows and counts, with an explicit missing-evidence fallback.
- Operate on stable account IDs, not emails or row indices. Scope selection to the filtered list; freeze the exact list for review. Only trusted, inactive email recovery targets are selectable in that group. Recheck the latest eligibility before submission. Use the existing authenticated DELETE with an optional expected status checked at the write so a recovered account is protected if its status changes during confirmation. Keep history and existing single-delete behavior. When a quota projection differs from the stored lifecycle, supply the stored value separately for writers; compare both in review and the lifecycle at the write.
- Process one chosen account at a time, never retry destructive requests automatically. Show partial results and refresh projections at the end. Prefer this over a bulk endpoint with new authorization, audit and transaction semantics.

## Risks / Trade-offs

Independent operations are not atomic. A lost response must remain unconfirmed until the list is refreshed. The status precondition detects status changes, not a new identity with the same ID and status. Retain the operator's opportunity to review labels and account identifiers. The old API may lack diagnostic fields; never synthesize counts from different sets.
