# Tasks

## 1. Regression

- [x] 1.1 Reproduce the mismatch on both Images operations, including JSON, streaming, first-frame completion and missing counters. Cover native Images and ordinary Responses as controls.

## 2. Implementation

- [x] 2.1 Read terminal image-tool usage for the marked attempt and use it in the first log insert while preserving host metrics and key settlement.
- [x] 2.2 Sync the canonical Images requirements, context and client documentation.

## 3. Verification

- [x] 3.1 Run the Images and stream regressions, lint, type checking and OpenSpec validation. The two targeted files passed 20 tests and the remaining suites passed 482.
- [x] 3.2 Compare the client, key limit and request logs for the same eight operations on the isolated release image. All three reported 280 tokens; each operation produced one PNG and one upstream call.
