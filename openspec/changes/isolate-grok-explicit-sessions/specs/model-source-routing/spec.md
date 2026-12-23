## ADDED Requirements

### Requirement: Grok explicit conversations isolate the upstream cache key

For Grok JSON and SSE Responses the gateway SHALL replace a client cache key with an opaque identity scoped to the authenticated key, effective access, source, public and mapped model and explicit conversation. It MUST omit the key without an authenticated tenant or explicit conversation. Source overrides MUST NOT supply the identity. Client-visible events MUST omit provider echoes of the routing key.

#### Scenario: Explicit identity crosses formats

- **WHEN** the same tenant continues a session on the other HTTP route or switches between JSON and SSE
- **THEN** the provider sees the same isolated key, even if a different account handles the turn
- **AND** changing the tenant, model, access scope or conversation selects a different key

#### Scenario: Common instructions are insufficient

- **WHEN** unrelated requests share instructions without an explicit conversation
- **THEN** the gateway does not infer a shared session from those instructions

### Requirement: Grok explicit session affinity is a bounded preference

With sticky threads enabled the worker SHALL prefer a prior successful account for an explicit session within the configured cache affinity lifetime. The worker MUST bound preferences, recheck account and model eligibility, and use fair selection among remaining free candidates. Temporary occupancy MUST NOT move an established preference. Disabling soft affinity MUST preserve cache isolation and all hard continuity checks.

#### Scenario: Concurrent use and recovery

- **WHEN** a continuing dialogue's preferred account is busy and a free eligible alternate is available
- **THEN** the alternate can serve this stateless turn and the next turn prefers the original account once free

#### Scenario: Selection excludes ineligible accounts

- **WHEN** a preference is expired, disabled or its account is ineligible
- **THEN** the request follows normal selection without granting any new access
- **AND** a failure or cancellation cannot establish a preference
