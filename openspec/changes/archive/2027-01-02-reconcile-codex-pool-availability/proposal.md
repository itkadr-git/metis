# Proposal

## Why

The overview counts some reauthentication sessions as eligible, while its Accounts header subtracts only active badges from the total. For 224 accounts and 195 eligible sessions the lower line can therefore claim 40 unavailable instead of 29. The saved multi-provider inventory and historical sign-in warnings make the totals hard to reconcile.

## What Changes

- Use the same Codex snapshot for both dashboard counts. Identify the pool, explain the overlap and keep the full inventory separate.
- Expose the pool's eligibility decision to authorized account operators and let them inspect the corresponding current rows without initiating operations.
- Keep old snapshots, partial data and restricted sessions safe. Hide links that the current session cannot use.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `frontend-architecture`: consistent dashboard availability and access-aware links to Codex lists.

## Impact

Accounts read projection, dashboard and account navigation, translations, tests and operator guide. No migration or change to routing, credentials or automatic sign-in scheduling.
