## ADDED Requirements

### Requirement: Grok reasoning state must resolve to one eligible owner

An authenticated Grok Responses request replaying opaque reasoning state MUST use only the credential generation that issued every supplied block in the same key, permission, source and model scope. Only successfully settled outputs may establish ownership. The worker MUST bound ownership lifetime and capacity, keep state out of diagnostics and forbid spillover even with soft affinity disabled.

#### Scenario: An eligible owner serves a continuation

- **WHEN** a caller sends a previously issued `reasoning.encrypted_content` block in full history on either HTTP route
- **THEN** the gateway uses its original eligible grant for JSON or SSE regardless of soft preferences
- **AND** ordinary stateless turns can still use other free accounts

#### Scenario: State is unknown, out of scope or ambiguous

- **WHEN** a reference was never successfully issued here, was evicted, expired, belongs to another access scope, or conflicts with another owner
- **THEN** the gateway rejects it with `400 model_source_continuity_unsupported` before reserving usage or selecting an account

#### Scenario: The owner is busy or unavailable

- **WHEN** the original grant is busy, paused, cooled, replaced or no longer supports the mapped model
- **THEN** a busy owner yields `503 model_source_busy` and an ineligible owner yields `503 grok_owner_unavailable`
- **AND** the request releases its reservation without contacting a different account

### Requirement: Grok rejects unsupported remote input state before selection

Both Grok Responses routes SHALL reject unsupported references to stored items and hosted tool state before account selection or usage reservation. Ordinary function declaration parameters and textual function outputs MUST remain data.

#### Scenario: A stateless continuation attempts to use a hosted object

- **WHEN** the input contains an item reference, a hosted container, a vector store reference or remote MCP state
- **THEN** the gateway returns `400 model_source_continuity_unsupported` without dispatching to any account
