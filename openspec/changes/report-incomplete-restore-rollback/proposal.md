# Proposal

## Why

The restore service detects failed compensation but the dashboard maps that failure to a confirmation of successful rollback. An administrator could resume traffic against partially restored records.

## What Changes

- Return a separate safe conflict code and an inspection instruction when rollback cannot complete.
- Keep the existing confirmation for successful rollback and discard potentially stale routing and settings snapshots on incomplete rollback.
- Preserve an account's pending deletion and history choice during rollback without adding these local fields to the portable backup.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `account-backup-restore`: distinguish incomplete rollback from a fully compensated restore failure at the dashboard boundary.

## Impact

The backup service error taxonomy, dashboard restore route, operator guidance and API regression coverage. No schema or backup format change.
