# Proposal

## Why

The Gemini Web registry can release expired or revoked prepared clients, but no application owner drives that cleanup. An embedding with a trusted sign-in authority needs the registry to start and stop with the serving worker, including when a request fails or the worker exits during a sweep.

## What Changes

- Allow a host to supply the web grant resolver and operation policy when constructing the application. Create one registry per enabled lifespan, using the application's local store.
- Sweep stale sessions without overlapping work. Close admission on shutdown and track client cleanup within the worker's existing drain budget.
- Keep an incomplete shutdown from being recorded as clean while allowing subsequent service teardown to proceed.

## Capabilities

### New Capabilities

### Modified Capabilities

- `model-source-routing`: tie the managed Gemini Web registry to the worker lifespan and its shutdown contract.

## Impact

Internal application construction, lifecycle integration and tests. The default application has no web authority. This change adds no routes, credentials, public activation or background sign-ins.
