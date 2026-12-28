# Proposal

## Why

A verified Cursor connection currently stores a grant but no model inventory. Even with explicit API-key assignment, the pool cannot distinguish which account supports the requested model.

## What Changes

- Discover eligible base model IDs with the same personal key used for verification, before discarding it. Require a usable catalog before replacing a grant.
- Save each verified owner's inventory and missing managed mappings atomically with the encrypted grant. Respect paused accounts and operator configuration.
- **BREAKING**: Require a current observation for subscription execution and client discovery. An older Cursor account must reconnect to establish model support.
- Report model availability separately from key permissions and actual inference.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `cursor-auth-usage`: read a bounded catalog with the personal credential.
- `account-providers`: bind inventory to the grant and report safe setup status.
- `model-source-routing`: constrain discovery and serving to the owner's observed upstream models.
- `frontend-architecture`: show setup and actionable model access on both verified login paths and account rows, and match the account to protected request history.

## Impact

Cursor client, onboarding, model source provisioning, client inventory and selection. Reuse existing sync and capability tables. No credential retention beyond the encrypted grant, client permission edits, new dependencies or automatic billable probes.
