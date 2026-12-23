## ADDED Requirements

### Requirement: The Russian dashboard covers the complete message catalog

The dashboard SHALL resolve Russian and regional Russian language preferences to `ru` using the existing language selector and persistence policy. Russian resources MUST cover the English message keys, preserve interpolation parameters and numbered inline components, and support Russian grammatical count forms for pluralized messages. Protocol identifiers and proper product names MAY remain in their original spelling.

#### Scenario: An operator chooses Russian

- **WHEN** an operator selects Russian on the dashboard or opens a saved Russian session
- **THEN** model access, accounts, routing, reporting, settings and navigation labels resolve from the Russian resources
- **AND** localized counts and filter summaries render without unbound placeholders
