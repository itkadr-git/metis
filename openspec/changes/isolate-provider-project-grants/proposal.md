# Proposal

## Why

Changing an account's project while keeping its credentials allowed a lease for project A to pass validation for B. A new request for B could also select a model observed only in A. Refresh time and ciphertext do not identify a project.

## What Changes

- Include the project in provider ownership, lease validation and conditional writes. Model selection and discovery can be restricted to a selected project.
- Retire the affected identity's catalog proof when the project changes, including imports and restores. Preserve proof for a repeated stamp of the same project.
- Keep provider projects out of operator and client responses.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `account-providers`: project-scoped grants and model eligibility.
- `account-backup-restore`: isolate local model proof on project replacement and preserve rollback.

## Impact

Shared provider persistence and selection. Existing release connector boundaries, schema and portable backup format are retained.
