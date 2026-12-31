# Proposal

## Why

Downstream detach, a terminal frame and abort cleanup can all observe the same live API-key reservation while one release is awaiting the database. The row transitions once, but redundant attempts take another session and compete for the SQLite writer. A deterministic simulation and a file-backed SQLite bridge turn reproduce this on `8135a37`.

## What Changes

Coordinate concurrent cleanup for one bridge request. Preserve the reservation until release succeeds, retain recovery on storage failure and check physical calls separately from the effective quota adjustment.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `responses-api-compat`: require one release during overlapping cleanup, with retry after failure and cancellation-safe ownership.
- `deterministic-proxy-simulation`: turn the known redundant-release failure into an enforced invariant with a negative control.

## Impact

HTTP bridge cleanup and its request state, deterministic simulation and database-backed regressions. The database compare-and-set remains the final cross-session safeguard.
