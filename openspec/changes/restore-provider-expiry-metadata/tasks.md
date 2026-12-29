# Tasks

## 1. Restore compatibility

- [x] 1.1 Reproduce stale expiry on the restore endpoint with an existing provider row; assert replacement and compensation using historical data.
- [x] 1.2 Clear absent access expiry when updating an identity and verify that the supplied expiry, including an expired value, is honored.
- [x] 1.3 Sync the contract, rationale and operator guidance. Validate the change and canonical spec strictly.

## 2. Transfer verification

- [x] 2.1 Export a project-bound Gemini identity from a separate test store. Verify cold selection, independent approval and discovery, repeat import and local confirmation invalidation via HTTP restore.
- [x] 2.2 Verify the backup and Gemini regressions, lint and type checking.
