## Context

The project entry point already verifies access and the transport owns a lease through EOF. The projector currently publishes a terminal at EOF, and a separate caller must commit its tool step. The general SSE settlement wrapper runs after handing out frames, too late to retract a call.

## Goals / Non-Goals

Give internal project attempts the existing quota, admission and request-log lifecycle. Preserve the low-level transport for uncommitted protocol tests. No public registration, new storage, payment authority or cross-replica replay.

## Decisions

- Use the selected source and key snapshot, a source slot and ApiKeysService with the project's session factory. Return the actual reservation transition result to this caller. Refuse an applicable monetary limit without complete input/output prices before upstream I/O. Keep optional catalog valuation distinct from router membership.
- Prepare and encode the entire final batch before settling. Keep the projector and parser uncommitted until settlement, a fresh leased-access check and synchronous history publication. Existing failure projection replaces a rejected batch. A settled reservation stays settled even if later access verification fails.
- Finish the same SourceDispatch on every context exit. Use its one-shot accounting and log latches and defer cancellation across durable operations. Preserve measured counts separately from the stream estimate policy. The project session factory also owns request logs.

## Risks / Trade-offs

The ledger and in-memory replay store cannot be atomic. Lost access after a successful charge fails closed for delivery and leaves the single charge and an error log. A best-effort log is separate from the durable reservation. Reverting the adapter change needs no data migration.
