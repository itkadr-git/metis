## ADDED Requirements

### Requirement: API-key forms explain opt-in sources

The API-key create and edit forms SHALL explain that Cursor and managed Grok require explicit source selection. A blank selection SHALL NOT be described as granting universal access. The model allowlist SHALL remain independent of source selection.

#### Scenario: An operator adds Cursor to an existing key

- **WHEN** an operator selects a Cursor source and saves without changing the model allowlist
- **THEN** the form submits the selected source ID with the existing source policy check, preserves other selections and leaves the allowlist untouched

#### Scenario: An operator reviews a key without selected sources

- **WHEN** the operator opens either form with no sources selected
- **THEN** the visible guidance explains the explicit assignment requirement for Cursor and managed Grok even when all models are allowed

#### Scenario: Review the policy with a long localized transport label

- **WHEN** an operator opens the Russian create or edit form on a 320-pixel-wide screen
- **THEN** the transport choice fits the form without horizontal scrolling and the primary action remains reachable
