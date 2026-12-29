# Proposal

## Why

The published Google AI profile list contains numbered labels and bridge addresses. It is not a Metis account backup. Operators need to separate profiles with no apparent local counterpart from possible duplicates before asking owners to authorize access.

## What Changes

- Add an offline `codex-lb gemini-review` command for the published profile registry and an authorized, Gemini-filtered provider list.
- Return counts and profile numbers grouped by the next review step. Keep ambiguous matches and unusable labels visible.
- Reject malformed or credential-bearing schemas without echoing input. Keep sign-in, project access, billing and catalog setup separate.

## Capabilities

### New Capabilities

- `provider-inventory-review`: read-only comparison of provider profile metadata before onboarding.

## Impact

CLI, tests and operator instructions only. No database or network connection, new service, stored mapping or change to the set of released connectors.
