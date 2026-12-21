## ADDED Requirements

### Requirement: Antigravity sign-in does not grant model-source serving

Metis SHALL NOT select stored Antigravity sign-in OAuth credentials for model-source inference. Activation and provider-project metadata SHALL NOT enable source projection or allow an Antigravity account to substitute for another provider's serving lease.

#### Scenario: An active Antigravity account cannot serve a Grok request

- **GIVEN** a selected Grok model source, no active Grok accounts, and an active Antigravity account with project metadata
- **WHEN** a client sends a Responses request for the Grok model
- **THEN** the route returns the Grok no-active-account error without contacting an upstream and releases the request reservation
