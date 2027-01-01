# Proposal

## Why

On a drained instance the same zero request, bridge and persistence counters were observed with an open usage reservation and after its release. Operators preparing an upgrade need to distinguish these two cases before requesting a recovery snapshot.

## What Changes

- Provide a separate, read-only loopback check for an operator who has already started a reversible drain.
- Observe local request, bridge and persistence work and check for outstanding usage reservations in the configured store. Distinguish pending work from unavailable evidence.
- Cover live settlement, idle connections, database failures and drain changes during observation. Document the limits of the result.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `replica-operations`: operator checks before an upgrade snapshot.

## Impact

Internal operational API and drain middleware, tests and deployment guide. Existing lightweight status, Helm preStop and shutdown timing keep their current contracts.
