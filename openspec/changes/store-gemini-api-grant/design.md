# Design

## Context

A Google proof is internal and short-lived. The regular catalog refresher uses an already stored serving lease; a provisional database row would expose half of an enrollment to other requests. Generic provider imports and historical backups accept identity metadata supplied by the operator.

## Goals / Non-Goals

Support one explicit creation or one reviewed reconnect with catalog evidence. Keep public routes, subscription access, charges, automatic linking of legacy records, restoration and project changes outside this transaction.

## Decisions

- Share the existing bounded project catalog reader between stored leases and fresh grants. Only the access token goes to discovery. Recheck a trusted, synchronous local approval and expiry before every page and again under the write lock and after flushing. Scope the approval to this owner, model, project and target generation. Do not grant ongoing API authority.
- Serialize import after remote discovery with the provider-specific lock used for Cursor. Use one transaction for the existing lifecycle importer and its corresponding inventory. Preserve the stable request attribution reference, including when a reconnect replaces credentials during a pause.
- Allocate an opaque key in a reserved Gemini API namespace. Require an explicit existing generation for reconnection, including its previous project. Reject unexpected keys, duplicate subjects and conflicting normalized email hints instead of resolving ownership by order or label. The generic HTTP importer shares the lock and refuses the reserved namespace.

## Risks / Trade-offs

- A matching legacy profile may require operator review. Only an independently confirmed reconnect target may select an existing grant, and every enrollment requires a fresh proof.
- Catalog success is evidence of visibility. Model configuration, assignment, budget authorization and live model checks have their own gates. The changed code is internal to the restricted build.
