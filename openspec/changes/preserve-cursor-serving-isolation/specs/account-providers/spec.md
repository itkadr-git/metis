## ADDED Requirements

### Requirement: Cursor onboarding credentials stay isolated from model sources

Metis SHALL NOT project model sources or dispatch inference using stored Cursor onboarding credentials. Neither the API-key exchange nor the IDE sign-in credential profile SHALL substitute for a serving account of another provider.

#### Scenario: An active Cursor account cannot serve a Grok request

- **GIVEN** a selected Grok model source, no active Grok accounts, and an active Cursor account with either credential profile
- **WHEN** a client sends a Responses request for the Grok model
- **THEN** the route returns the Grok no-active-account error without opening an upstream stream and releases the reservation
