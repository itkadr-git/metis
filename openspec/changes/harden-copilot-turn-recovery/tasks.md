# Tasks

## 1. Connection failure semantics

- [x] 1.1 Add regressions for retryable resume failure, unconfirmed send, cleanup failure and no duplicate turn.
- [x] 1.2 Implement resume error mapping, best-effort cleanup and durable fail-closed cancellation.
- [x] 1.3 Expose session state in owner usage and sync specifications and documentation.

## 2. Verification and delivery

- [x] 2.1 Run Copilot and related tests, lint, type checking and strict OpenSpec validation.
- [ ] 2.2 Run packaged acceptance and publish the offline recovery slice. Live provider task/tool/reconnect acceptance remains separate.
