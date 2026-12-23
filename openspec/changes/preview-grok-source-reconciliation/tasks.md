## 1. Reproduce

- [x] 1.1 Cover missing, managed, disabled and conflicting manual sources through the dashboard API. Reproduced six HTTP 405 failures without the preview route.
- [x] 1.2 Cover permissions, stale observations, account transitions and failure privacy.

## 2. Implement

- [x] 2.1 Share the mapping and bounded discovery logic between preview and provisioning.
- [x] 2.2 Offer deterministic choices, per-account effects and a revision only on safe plans.

## 3. Verify

- [x] 3.1 Verify no writes, idempotency, aliases, price preservation and neighboring discovery/serving regressions using isolated storage. 19 preview cases and 225 neighboring tests passed on temporary SQLite with synthetic provider responses.
- [x] 3.2 Synchronize canonical requirements, run OpenSpec, lint and type checks. Strict change and capability validation, the normal 80-spec sweep, make lint and ty passed.
