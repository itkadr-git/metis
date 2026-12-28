# Design

## Context

Source restrictions are optional for ordinary model sources. `None` represents an unscoped key or anonymous caller; an empty set is a scoped key with no sources. Neither is consent to use a Cursor subscription. New sources must be safe to add before any client key is changed.

## Goals / Non-Goals

- Enforce opt-in at client discovery, HTTP selection, refusal and final stream opening. Keep key cache invalidation on the existing API-key update path.
- Keep administrative inventory independent of key assignment. Provider model discovery, lifecycle synchronization and live usage acceptance are separate C05 steps.

## Decisions

Use one Cursor-specific membership predicate. Check the actual source kind when listing or selecting a row, not just its public name. Never change the shared meaning of an empty source list: doing so would revoke access to unrelated compatible sources. Keep the existing 404 for an unknown model and the direct WebSocket HTTP requirement.

The Russian inherited HTTP transport label is wider than a compact form column. Let the trigger take the column width and wrap onto a second line rather than clipping the selection.

## Risks / Trade-offs

Legacy callers relying on implicit Cursor access need explicit assignment. When restricting an existing key, include the other sources it should retain. No migration or automatic grant is performed. Rollback is a code revert; disable Cursor first to avoid restoring implicit access.
