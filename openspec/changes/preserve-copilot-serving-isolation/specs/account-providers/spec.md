## ADDED Requirements

### Requirement: Copilot onboarding credentials stay isolated from model sources

Metis SHALL NOT project model sources or dispatch inference using stored GitHub Copilot onboarding credentials. A Copilot account SHALL NOT substitute for an account of another provider.

#### Scenario: An active Copilot account cannot serve a Grok request

- **GIVEN** a selected Grok model source, no active Grok accounts, and an active Copilot account
- **WHEN** a client sends a Responses request for the Grok model
- **THEN** the route returns the Grok no-active-account error without opening an upstream stream and releases the reservation
