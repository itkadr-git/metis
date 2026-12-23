## MODIFIED Requirements

### Requirement: Grok explicit conversations isolate the upstream cache key

For Grok JSON and SSE Responses the gateway SHALL replace a client cache key with an opaque identity scoped to the authenticated key, effective access, source, public and mapped model and conversation. It MUST prefer explicit identity over history matching and omit the key without an authenticated tenant or eligible conversation. Source overrides MUST NOT supply the identity. Client-visible events MUST omit provider echoes of the routing key.

#### Scenario: Explicit identity crosses formats

- **WHEN** the same tenant continues a session on the other HTTP route or switches between JSON and SSE
- **THEN** the provider sees the same isolated key, even if a different account handles the turn
- **AND** changing the tenant, model, access scope or conversation selects a different key

#### Scenario: Common instructions are insufficient

- **WHEN** unrelated requests share instructions without an explicit conversation
- **THEN** the gateway does not infer a shared session from those instructions

## ADDED Requirements

### Requirement: Grok transcript matching requires scoped evidence

Authenticated Grok Responses without an explicit conversation MAY reuse an isolated key only on a unique exact overlap of bounded prior-turn digests within the same access, model and full-instruction scope and affinity lifetime. A miss on eligible history MUST select a fresh key and record a reset without logging content or identifiers. The worker MUST publish only successfully settled windows and prevent stale completions from replacing newer history.

#### Scenario: The caller extends and trims its conversation

- **WHEN** at least four contiguous items at the end of one successful history match the beginning of the next retained window, or both windows are identical
- **THEN** an unambiguous in-scope continuation reuses the same cache key for JSON and SSE
- **AND** the preferred account remains subject to normal eligibility and occupancy rules

#### Scenario: A summary or competing histories invalidate the evidence

- **WHEN** a caller supplies a summary with no verified overlap or a window matching multiple histories
- **THEN** the gateway records a reset and uses a separate identity

#### Scenario: Two turns extend one successful history

- **WHEN** a competing branch settles first or another branch is cancelled or rejected
- **THEN** a late or unsuccessful completion cannot displace the successful branch
