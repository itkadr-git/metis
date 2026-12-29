# Design

## Context

A restored provider record is addressed by provider and local account key. That address can stay constant when the stored Google subject changes. The backup codec already permits a null or absent subject. Serving grants can outlive an import, and an in-flight catalog lookup can have started before the first local observation exists.

## Goals / Non-Goals

Bind Gemini's existing local evidence, conditional writes and pinned owners to the exact subject. Preserve version 1 ciphertext, grant time, existing project checks and other providers' identity rules. The subject is a consistency check; proof of ownership and project approval stay independent.

## Decisions

- Compare the restored subject without folding or trimming. Apply the same rule for normal restore and compensation. Clear a missing subject on Gemini replacement so legacy records cannot inherit a different identity.
- Capture the subject in the internal grant snapshot. Check it on selection, source resolution, catalog start and finish, and in the conditional SQL statements for lease operations. A null value means only a row with a null subject. An earlier grant cannot become valid by rediscovering the same model for a different owner.
- Reuse the current synchronization status and attempt ID to retire old observations and compensate when verification fails. Keep subjects out of rendered leases and diagnostics.

## Risks / Trade-offs

A legacy import that loses the owner now needs confirmation before use. Scope this behavior to Gemini. A later observation may already have replaced capability rows when rollback runs; invalidate its evidence instead of reviving an earlier success marker for those rows.
