## ADDED Requirements

### Requirement: Shared first-party OAuth warning remains provider-safe

Antigravity SHALL use the shared Google first-party trust-warning recognition without changing its loopback callback, state validation, or account-key rules.

#### Scenario: Antigravity accepts the same first-party warning

- **WHEN** the shared Google flow encounters the recognized trust warning
- **THEN** it uses the same `Login` consent action and preserves all Antigravity callback checks
