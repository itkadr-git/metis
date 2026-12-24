## ADDED Requirements

### Requirement: Frontend coverage selects its JSX runtime

The checked-in `bun run test:coverage` command and the `make frontend-test` target SHALL select the development JSX runtime required by Vite coverage instrumentation. They MUST NOT depend on the caller setting `NODE_ENV` manually. Component tests MUST execute with their normal assertions and the configured coverage thresholds.

#### Scenario: Coverage runs without a caller environment override

- **WHEN** a developer invokes `make frontend-test` or `bun run test:coverage` without setting `NODE_ENV`
- **THEN** component JSX executes without `jsxDEV is not a function`
- **AND** the suite reaches its normal test and coverage-threshold result
