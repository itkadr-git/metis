## ADDED Requirements

### Requirement: Shared localized chooser preserves Antigravity identity

Antigravity SHALL recognize the same Indonesian Google chooser labels while preserving its own-email selection and provider-specific callback validation.

#### Scenario: Antigravity uses the localized chooser safely

- **WHEN** an Antigravity sign-in reaches the Indonesian chooser
- **THEN** the shared flow recognizes it and keeps the existing identity restrictions
