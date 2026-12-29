# Spec Delta

## ADDED Requirements

### Requirement: Gemini model observations belong to one authorized project grant

An internal Gemini catalog refresh SHALL require explicit API approval for the selected project and its active, unexpired account grant. It MUST retrieve only bounded model metadata, verify authorization throughout pagination and publish only a complete list of canonical generation model IDs. It MUST NOT expose provider diagnostics, pagination tokens or credentials, enable a public source, or infer permission to generate from discovery.

#### Scenario: First refresh and later replacement

- **WHEN** an approved account without model observations completes discovery across multiple pages
- **THEN** the complete set of generation models becomes eligible for that account and project together
- **AND** a later complete list replaces it, including an explicit empty list

#### Scenario: Permission failure or incomplete refresh

- **WHEN** the provider rejects the grant or denies project access
- **THEN** previous model observations for that grant become ineligible
- **AND** a timeout, cancellation, temporary failure or invalid page alone cannot replace a prior successful list with partial results

#### Scenario: A grant or refresh is superseded

- **WHEN** the project or grant changes or another worker starts a newer observation during discovery
- **THEN** the delayed result cannot overwrite the current observation
- **AND** replacing the Gemini grant invalidates prior confirmation even if the project and refresh timestamp are identical
