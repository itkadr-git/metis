# Tasks

## 1. Explain outcomes

- [x] 1.1 Cover the overview and local list with tests for historical, ambiguous, live and stopped records; expose trusted status and reconciled reasons.
- [x] 1.2 Render localized reasons on overview, row and detail and isolate current recovery work, keeping legacy API compatibility.

## 2. Review selected removals

- [x] 2.1 Test and enforce an optional status precondition on the normal account deletion write.
- [x] 2.2 Cover list selection, cancellation, confirmation, changing eligibility, partial failure and permission boundaries. Implement history-preserving reviewed removals in Accounts and email recovery.

## 3. Verify and document

- [x] 3.1 Sync the capability specs and update operator guidance. Validate the change and canonical specs.
- [x] 3.2 Run isolated API, UI and browser checks with synthetic data, including narrow and wide Russian layouts, then verify the build.
