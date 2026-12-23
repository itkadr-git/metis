## 1. Regression and implementation

- [x] 1.1 Prove complete primary pending records enter the queue while cooldown, active, halt and incomplete states stay out.
- [x] 1.2 Prove stale active records without a fresh lease are cleaned and cancelled without consuming a failure.
- [ ] 1.3 Verify production pending records enter the queue and stale record 30 is recovered.

## 2. Verification and delivery

- [x] 2.1 Run focused scheduler/supervisor tests, lint, type and strict OpenSpec validation.
- [ ] 2.2 Publish, deploy and check pending → queue → running transitions without bypassing queue gaps.
