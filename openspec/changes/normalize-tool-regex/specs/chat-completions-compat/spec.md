## ADDED Requirements

### Requirement: Chat function tools use upstream-safe regex constraints

When converting Chat Completions function tools to the Responses contract, the system MUST apply the same recursive look-around pattern removal used by native Responses requests.

#### Scenario: Chat tool with look-ahead pattern

- **WHEN** a Chat Completions function tool contains a look-ahead pattern in its parameters
- **THEN** the converted Responses request omits that unsupported pattern
- **AND** the remaining function schema is preserved
