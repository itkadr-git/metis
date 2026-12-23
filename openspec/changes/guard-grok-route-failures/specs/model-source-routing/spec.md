## ADDED Requirements

### Requirement: Grok route ownership survives catalog failures

A reserved `grok/` candidate, including the effective model enforced by a key, SHALL stay within Grok routing. WebSocket SHALL decide Grok ownership before source lookup. Failed native and v1 HTTP Responses or compact source lookups SHALL return `503 model_source_lookup_unavailable` with a safe error. These failures MUST NOT select Codex accounts, call another source or charge the key.

#### Scenario: Catalog failure at any HTTP lookup

- **WHEN** the enabled, disabled or ownership lookup for a Grok model fails
- **THEN** the gateway returns the fixed 503 error before admission and omits internal details

#### Scenario: Grok on a fresh or reused WebSocket

- **WHEN** the source database is unavailable and a Grok turn is submitted
- **THEN** the existing HTTP-transport guard handles the turn without querying the catalog or sending it to the subscription upstream
- **AND** ordinary non-reserved names keep their current lookup-failure policy

### Requirement: Grok Chat Completions requests are refused explicitly

The Chat Completions endpoint SHALL reject an effective Grok model with `400 model_source_chat_unsupported` after normal access validation and before selecting any upstream or reserving key usage. The error SHALL direct the caller to Responses.

#### Scenario: Both accepted chat request shapes

- **WHEN** a caller supplies messages or Responses-style input, with streaming enabled or disabled, for a direct or key-enforced Grok model
- **THEN** the proxy returns the explicit refusal even when a generic source advertises the same name
