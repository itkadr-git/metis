## 1. Scheduler

- [x] Rotate the bounded account scan across successive ticks while preserving deterministic ordering and existing report semantics.

## 2. Regression coverage

- [x] Prove that an eligible account beyond the first scan prefix is enqueued by a later tick.
- [x] Run the auto-relogin and supervisor test suites and strict OpenSpec validation.

## 3. Production acceptance

- [ ] Verify the production account at the former scan boundary is enqueued by the scheduler after deployment.
