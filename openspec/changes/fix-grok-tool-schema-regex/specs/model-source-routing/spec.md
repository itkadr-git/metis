## ADDED Requirements

### Requirement: Grok function parameter schemas omit unsupported Unicode patterns

When a function schema in `tools`, `additional_tools` or `tool_search_output` contains an unescaped Unicode property escape (`\p{...}` or `\P{...}`), Grok Responses routes SHALL replace it with a relaxed structural schema preserving only types, annotations and object properties. Unaffected schemas, the original payload and non-Grok behavior MUST be preserved.

#### Scenario: An incompatible pattern occurs in a function declaration

- **WHEN** a top-level, supplemental or tool-search result declaration uses a Unicode property escape in a parameter `pattern`, including nested object or array subschemas outside negation
- **THEN** the outbound Grok payload preserves the declaration and its types, annotations, object property names and structure without composition, negation, references or regex constraints
- **AND** the submitted payload retains its original schema

#### Scenario: An incompatible pattern occurs under negation

- **WHEN** an affected schema contains `oneOf`, `not` or reference keywords that could become stricter or dangling after partial normalization
- **THEN** the relaxed schema omits those constructs instead of changing their meaning
- **AND** the submitted payload retains its original schema
