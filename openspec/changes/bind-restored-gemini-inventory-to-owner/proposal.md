# Proposal

## Why

Restore checks the Gemini project, access ciphertext and refresh time but the same record can carry a different Google subject. Catalog confirmation, in-flight work and delayed writes must respect that owner boundary even if the remaining fields match.

## What Changes

- Retire local Gemini catalog confirmation when the restored subject changes, appears or disappears, including an omitted subject on a legacy row.
- Include the exact stored Gemini subject in the owner, lease, conditional updates and catalog publication checks.
- Preserve the existing rollback rule for concurrent catalog observations and the independent identities of other providers.

## Capabilities

### Modified Capabilities

- `account-backup-restore`: define subject replacement, preservation and rollback behavior for Gemini.
- `account-providers`: scope a Gemini grant and conditional writes to its original subject.

## Impact

Provider state and backup restoration in the existing schema, integration tests and operator guidance. No new configuration or provider API requests.
