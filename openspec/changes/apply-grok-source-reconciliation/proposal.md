## Why

The preview identifies an operator-selected source, but sync, discovery and serving currently identify a managed source by one reserved ID. Renaming an existing source would invalidate assignments and log attribution. The operator needs a safe way to confirm one reviewed plan.

## What Changes

- Add conditional application of a Grok catalog preview with server-side revalidation and conflict handling.
- Store the managed source selection independently of the model source ID. Keep the original row, aliases, prices, disabled rows and key assignments.
- Use that selection for setup, future syncs, both catalogs and both streaming Responses routes. Retain the prior legacy behavior before any source selection.

## Capabilities

### Modified Capabilities

- `grok-model-source`: atomic, reviewed source adoption and durable managed ownership.

## Impact

Adds a binding table, a protected dashboard route and a managed owner lookup for Grok. Uses existing source and provider-account inventory tables. No data migration of existing assignments. The dashboard confirmation UI follows separately.
