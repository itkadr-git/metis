## Why

A Grok account can have a confirmed source and successfully serve a stream while the dashboard picker, client lists and single-model lookup cannot find its public ID. An empty Codex registry also prevents the picker from reading independent sources.

## What Changes

- Publish eligible Grok names from current account observations through a dedicated catalog projection. Keep private mappings and operator metadata out of responses.
- Apply client key assignment and exact model restrictions consistently across lists, the Codex data alias and retrieval. Keep the dashboard picker independent of the Codex bootstrap catalog.
- Reserve `grok/` for the Grok source projection and Responses selection even if a registry or another source repeats the name.

## Capabilities

### Modified Capabilities

- `model-catalog-compat`: catalog visibility, retrieval, privacy and parsing for subscription-backed Grok models.
- `model-source-routing`: align source ownership with discovery and remove the previous blanket exclusion from lists.
- `api-keys`: support an optional source-policy precondition on an assignment PATCH. Reject stale operator decisions before replacing the list.
- `frontend-architecture`: show assignment changes and require explicit consent to remove a restriction. Refresh stale comparisons without resubmitting.
- `grok-auth`: continue from a successful sign-in or a saved Grok account to model and key access review. Reuse the key editor for confirmation.

## Impact

Affects the dashboard model picker, `/v1/models`, the Codex catalog, and the Responses source lookup. Uses the inventory from `complete-grok-subscription-onboarding`. This increment covers model discovery; protocol expansion and live inference verification are separate increments.
