## Context

The pilot reviews the current key generation. Internal project selection instead reads the key by ID, and the same scope controls transport revalidation, signed steps, local conversation attribution and per-operation image checks.

## Goals / Non-Goals

- Make rotation observable at existing internal authorization boundaries without an extra database query or a new ledger.
- Keep the trusted caller responsible for authenticating the initial request. Keep pilot discovery and execution separate; do not add a public endpoint or authorize spending.

## Decisions

- Use the existing non-mutating key review for a consistent key and generation in each project snapshot. A display prefix or mutable display name is not a credential identity.
- Include the generation in the scope digest at selection and transport revalidation. Reuse scoped lookup of signed calls, conversation observations and operation proofs instead of invalidating shared state for every client.
- Compare the current scope on resolution for text and images. Retain the transport check for independently resolved exchanges. Use the existing access-changed outcome and settlement cleanup.

## Risks / Trade-offs

- Rotation after an upstream write cannot recall transmitted contents. Revalidate at the terminal and after settlement, with no second debit or automatic replay.
- Workers hold old bounded history until its usual eviction. New credentials cannot address it. Re-run any required image checks explicitly.

## Migration Plan

No schema or policy migration. Roll out with the next approved application build. A rollback to a previous build restores its internal handling of key rotation; keep internal requests stopped during rollback.
