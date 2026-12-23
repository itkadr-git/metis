## 1. Contract and persistence

- [x] 1.1 Reproduce missing confirmation at the HTTP route and cover stale input, permissions, rollback and concurrent application. Before implementation all three create and adopted-owner scenarios stopped at HTTP 405.
- [x] 1.2 Add the provider binding with a single-head migration, preservation of existing data, deletion semantics and round-trip tests. SQLite round trip and schema check passed at `20261222_020000_provider_model_source_bindings`.

## 2. Application and routing

- [x] 2.1 Revalidate the selected preview and commit observation, binding and additive mappings atomically.
- [x] 2.2 Resolve the reviewed ID in setup, sync, client discovery, service selection and managed account eligibility.
- [x] 2.3 Verify exact assignment and ownership across native and v1 routes, including a disabled or deleted owner. Both forced HTTP and bridge settings honored the reviewed ID, refused competing keys, and returned 503 when disabled and 404 when deleted. Both WebSocket guards required HTTP.

## 3. Verification

- [x] 3.1 Synchronize requirements and context and validate OpenSpec.
- [x] 3.2 Run isolated migrations, regression tests, architecture, lint and type checks. SQLite: 19 migration tests, 38 preview and apply tests, 39 Responses and catalog tests and 130 neighboring regressions passed. `make lint`, `ty check` and `git diff --check` passed.
