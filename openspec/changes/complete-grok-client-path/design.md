# Design

## Context

The existing source helper and per-account inventory are separate. The picker exits early on an empty Codex registry, and the Codex response serializer forwards arbitrary raw fields. A generic model with the same spelling can otherwise mask the actual owner.

## Goals / Non-Goals

Use one read-only projection for dashboard and clients. Keep the existing API shapes, source permission semantics and request settlement. This change does not add provider calls on reads or alter the protocol of inference requests.

## Decisions

- Query distinct supported upstream IDs using the same account, grant and expiry predicate as serving. Only fetch support when an eligible source participates. Resolve operator aliases before publishing; private metadata is excluded by construction.
- Require exact source and model permission before constructing either Codex array. Keep public `grok/` entries out of generic projections and raw registry paths. Reserve the prefix in Responses lookup as well.
- Preserve the existing detail route with its path converter and shared list builder. Keep scoped catalog responses private and require revalidation after changes to key or account policy.

## Conditional source assignments

`PATCH /api/api-keys/{id}` accepts an optional `expectedSourcePolicy` snapshot alongside a complete `assignedSourceIds` list. The snapshot contains `sourceAssignmentScopeEnabled`, `assignedSourceIds`, `allowedModels`, `enforcedModel` and `isActive` from the last read. A scoped empty set and unrestricted access are distinct. Source and model order is insignificant. Check under the key row lock or the SQLite write lock, then apply the patch in the existing transaction. A mismatch returns `409 source_policy_changed`. The dashboard reviews the difference again before a new write. The new field is optional for existing API clients. A source-only edit must not rewrite unrelated settings.

## Account-to-key handoff

The account row and the successful sign-in hand off the same Grok account key. Load the current account and its setup again, scoped to Grok, and use the key list only for authorized operators. A selected key shows the intersection of its enforced model, allowlist and the account's models. Granting access to a source affects the pool, not just one account. Hand the chosen key and suggested source to the existing editor as a draft. The saved policy is the baseline; never pre-approve a PATCH or widen model restrictions. For operators without a key, offer the regular key creation flow. A legacy poll without setup information retains the existing close-and-refresh behavior.

## Risks / Trade-offs

- Stale or conflicting operator configuration: manual sources under review stay available to the configuration editor; discovery advertises only the managed inventory. Operator changes remain authoritative.
- A stale model name could be visible after a grant change: use database observations without caching visibility per process. Request dispatch rechecks eligibility.
- A projected model is a discovery result; subscription billing and end-to-end client usage still need isolated verification.
