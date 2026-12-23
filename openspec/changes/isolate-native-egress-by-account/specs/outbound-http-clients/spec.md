## ADDED Requirements

### Requirement: Native HTTP client pools are isolated by account scope

The native HTTP helper MUST partition cached reqwest clients by optional `client_scope`, proxy URL, connection timeout, and decoding policy. Account-owned Responses requests MUST use the stable local Metis account ID. Different non-empty scopes MUST NOT share clients or HTTP/2 connections; compatible requests with the same scope MUST retain connection reuse.

#### Scenario: Different accounts do not share a native HTTP client

- **WHEN** two account-owned Responses requests use different local account IDs
- **AND** their proxy and decoding settings are otherwise identical
- **THEN** the helper creates or reuses separate clients for those scopes
- **AND** a connection failure on one account has no other account's streams on that client

#### Scenario: Same account retains HTTP/2 reuse

- **WHEN** multiple requests use the same non-empty scope and compatible transport settings
- **THEN** the helper reuses the same cached client
- **AND** HTTP/2 connection reuse is preserved for that account

#### Scenario: Scope does not expose credentials

- **WHEN** an account-owned request is serialized for the native helper
- **THEN** its optional scope is the stable local account ID
- **AND** no OAuth access token or authorization value is copied into that field
