# Tasks

## 1. Verified connection

- [x] 1.1 Reproduce missing accountKey validation on the HTTP route with a stub personal identity; add identity, alias conflict, legacy and reauthorization regressions.
- [x] 1.2 Implement GET /v1/me using the existing bounded client. Cover user/service responses, redirects, failures, direct and routed egress in the Cursor unit suite.
- [x] 1.3 Bind one verified owner through the existing store, protect the generic path, and verify isolation, concurrency, error safety, pauses and duplicate prevention on disposable SQLite.

## 2. Dashboard

- [x] 2.1 Update the shared provider form and localized action. Verify a Russian operator finds Cursor and submits only the personal key, including offline/failed retries.
- [x] 2.2 Offer the same import from the automatic sign-in console. Verify provider switching and that the batch queue receives no Cursor payload.

## 3. Integration

- [x] 3.1 Sync requirements and context, run strict delta and canonical validation and inspect the scoped diff.
- [x] 3.2 Run targeted backend/frontend suites and static checks; exercise the Russian dashboard in an isolated browser before delivery.
