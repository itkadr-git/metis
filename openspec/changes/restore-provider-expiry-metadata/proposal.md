# Proposal

## Why

Restoring a historical version-1 provider account over an existing identity clears an omitted project but retains the previous access expiry. That expiry belongs to the replaced credential and can prevent the restored account from being selected even after its project is confirmed.

## What Changes

- Apply the same optional expiry and project semantics to restored and newly created provider accounts.
- Cover transfer, repeated restore, rollback and Gemini model selection through the existing HTTP backup endpoints using isolated stores.

## Capabilities

### Modified Capabilities

- `account-backup-restore`: define omitted access expiry on replacement consistently with the existing provider metadata contract.

## Impact

Only the application of version-1 provider rows changes. Existing backup shape, encryption-key checks, project approval and provider selection remain the governing contracts.
