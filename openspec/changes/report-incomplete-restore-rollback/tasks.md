# Tasks

## 1. Operator-visible rollback outcome

- [x] 1.1 Exercise committed changes, verification failure and both rollback outcomes through the restore API; verify row values and absence of success audit records.
- [x] 1.2 Distinguish compensation failure at the service and API boundaries; verify a fixed conflict response, cache invalidation and redaction even if a cache is unavailable.
- [x] 1.3 Preserve pending deletions on rollback; verify both history choices through deletion, failed restore and re-export.
- [x] 1.4 Document both outcomes and verify the delta and canonical account-backup-restore contract with strict validation.

## 2. Regression checks

- [x] 2.1 Run the backup API and service suites, formatting, lint and type checks for the updated paths.
