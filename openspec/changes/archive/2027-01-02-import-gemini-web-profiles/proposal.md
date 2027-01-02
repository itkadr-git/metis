## Why

The existing offline comparison cannot transfer the Google AI inventory to Metis. Operators need durable web profile records that survive retirement of the original service without treating a registry entry as verified access.

## What Changes

- Import a single organization's web profile numbers and normalized addresses into Metis from a bounded metadata snapshot, with a read-only preview and explicit apply.
- Return the stored inventory to authorized administrators independently of the source. Keep imported records unverified and separate from Gemini API accounts, assignments and request routing.
- Provide an additive table, atomic conflict handling, an audit count and release upgrade tests.

## Capabilities

### New Capabilities

### Modified Capabilities

- `provider-inventory-review`: add one-time web profile transfer and local inventory reads alongside the existing offline review.

## Impact

One new Alembic revision, CLI subcommand and administrator read endpoint. No service connector, additional dependencies, settings or client-side routes.
