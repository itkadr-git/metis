## ADDED Requirements

### Requirement: Unsupported tool regex constraints are removed before upstream forwarding

The system MUST remove `pattern` constraints containing look-ahead or look-behind constructs from function-tool parameter schemas before forwarding Responses requests to the ChatGPT/Codex backend. The removal MUST apply recursively to nested schema nodes, MUST preserve supported patterns and unrelated schema fields, and MUST NOT change non-function tools.

#### Scenario: Nested look-ahead pattern

- **WHEN** a Responses function tool contains a nested hostname pattern with a look-ahead
- **THEN** the upstream tool schema omits that `pattern`
- **AND** its type, format, properties, and other constraints remain present

#### Scenario: Supported pattern

- **WHEN** a function tool contains a supported regular-expression pattern
- **THEN** the pattern is forwarded unchanged
