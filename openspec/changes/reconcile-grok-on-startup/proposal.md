# Proposal

## Why

An existing active Grok account can have no model inventory and no managed source after an upgrade. It remains inactive for routing until an operator discovers and runs the catalog synchronization manually, so the model never reaches client catalogs.

## What Changes

- Run bounded initial model discovery for existing active Grok accounts whose inventory has never been synchronized, preserving explicit source choices and grant-ownership checks.
- Publish successful results through the existing catalog repository and show the resulting setup and models to operators. Preserve failure states and avoid automatic adoption of manual or disabled sources.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `grok-model-source`: define when previously stored accounts enter the existing discovery and provisioning path.

## Impact

Grok startup/catalog reconciliation, tests and operator documentation. Uses the existing discovery service, no new public endpoint or dependency.
