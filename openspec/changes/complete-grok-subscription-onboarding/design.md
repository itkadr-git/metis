# Design

## Context

The existing device flow already serializes token exchange per flow and the provider repository commits credentials. A model source represents a logical pool, whereas model availability belongs to a specific provider account. A previously staged fixed-model draft could neither distinguish those scopes nor handle partial failure.

## Goals / Non-Goals

Use one account identity and one successful token exchange per attempt. Expose a separately retryable setup outcome. This change does not add credential acquisition paths, assign client keys, copy provider secrets, substitute providers or infer billing rights from a catalog.

## Decisions

- Record authorization before discovery and hold only the per-flow lock over the bounded network call. On cancellation after persistence, repeating the poll can recover the saved account without consuming another grant. Separate admin retry operates on the stored identity. A failed catalog is not an authentication failure.
- Use two derived tables under the account's composite foreign key. Register a fresh attempt ID before I/O, close the transaction, then conditionally publish the result for that attempt and credential generation. Replace only this account's models on a valid non-empty result. Failed attempts retain the last successful inventory for diagnosis. This follows the separation of attempts and observations in Sub2API `backend/internal/service/grok_model_catalog.go` without importing its Go runtime.
- A reserved managed source ID and the existing unique `(source_id, model)` constraint make concurrent inserts idempotent. Insert missing mappings only; do not overwrite existing prices, names, aliases or enablement. Operator-created sources require explicit review. Check current account support before acquiring a lease. Existing keys do not automatically gain access to a newly discovered source.

## Risks / Trade-offs

- A late catalog can belong to a superseded grant → conditional writes reject superseded attempts and accounts no longer active.
- A provider can return an error in HTTP 200 or an unsupported inventory → reject it; never populate from fixture IDs. A manual source conflict requires operator review.
- Live model discovery and actual inference rights are independent → require isolated owner acceptance before release, including confirmation of the charge path.

## Migration Plan

Upgrade a disposable SQLite database from the previous head, verify drift and cascade behavior, downgrade and re-upgrade. Use a consistent snapshot and compatible build for rollback. Derived inventories can be rebuilt using the protected sync action after restoring the provider account. No backfill using live credentials during migration.
