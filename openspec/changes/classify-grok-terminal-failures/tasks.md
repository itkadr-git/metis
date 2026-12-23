## 1. Reproduce

- [x] 1.1 Assert public HTTP and in-stream failure codes, original HTTP status, usage, redaction and one attempt.
- [x] 1.2 Verify ordering, early close and stale grant protection.

## 2. Implement

- [x] 2.1 Preserve an allowlisted failure through public projection, JSON collection and logging.
- [x] 2.2 Apply the selected account's failure verdict after reservation handling and protect cancellation cleanup.

## 3. Verify

- [x] 3.1 Check the changed paths and adjacent provider, cancellation, tool, ownership and routing tests.
- [x] 3.1a Verify failure ordering under reservation release errors and release claims even when a health write fails.
- [x] 3.2 Sync canonical requirements and context; validate OpenSpec, lint and types.
