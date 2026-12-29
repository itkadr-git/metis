# Tasks

## 1. Bind requests to the authorized project

- [x] 1.1 Confirm the missing HTTP caller and inspect provider leases and official model methods.
- [x] 1.2 Require the selected Gemini owner, project, model and current permissions. Test refusals before lookup and changed access before generation.
- [x] 1.3 Bind delivery mode to the prepared turn; verify both methods, paths and headers over loopback HTTP.

## 2. Bound and project responses

- [x] 2.1 Decode limited JSON and SSE, including fragmented and malformed frames. Verify decoder limits and interruption handling.
- [x] 2.2 Verify projected text, tools and usage, denial after STOP, safe errors and release during cancellation.
- [x] 2.3 Sync the contract and context; validate matching OpenSpec scenarios.

## 3. Integration checks

- [x] 3.1 Run the Gemini, project access and release scope suites plus lint, types and strict OpenSpec validation.
