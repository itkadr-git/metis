# Design

## Context

Restore writes rows in separate transactions. The service distinguishes compensation failure in its message but the dashboard maps all restore exceptions to one fixed rollback confirmation.

## Goals / Non-Goals

**Goals:** Preserve the two outcomes across the API boundary, protect sensitive details and expire cache entries that may describe a different database state.

**Non-Goals:** Changing the export schema, authorization, database transaction boundaries or recovery from a full snapshot.

## Decisions

- Represent failed compensation with a subtype of the existing restore exception. This keeps offline consumers compatible and avoids matching exception text or exposing it to clients.
- Map the subtype before the parent. Use the existing cache invalidation routine when compensation fails because earlier row writes can still be committed. Keep success auditing on the success path only.
- Exercise the dashboard with a real export, committed data changes and a forced verification error. Inject the second failure inside compensation so its exception mapping is tested too.
- Keep pending deletion markers in the local pre-image only. Import intentionally clears them, but a failed import must restore the prior deletion request, including the choice to remove history. Keep deletion markers out of the export schema.

## Risks / Trade-offs

- A warning cannot repair a partial database → guide the operator to inspect it before proceeding.
- A cache backend error could mask the original failure → preserve the rollback warning if invalidation fails and log only a fixed diagnostic.

## Migration Plan

No schema or deployment changes. Existing clients can continue treating either outcome as a conflict.
