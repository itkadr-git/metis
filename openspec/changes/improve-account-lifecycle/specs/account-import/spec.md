## ADDED Requirements

### Requirement: Account import wakes model refresh

After a successful import, the application MUST request an immediate pass of the existing model refresh scheduler without restarting the service. Wake-ups MUST be coalesced with an in-progress or already requested pass and MUST retain existing leader election.

#### Scenario: Valid auth import requests model discovery

- **WHEN** an authorized operator successfully imports an account
- **THEN** the existing account identity, persistence, usage-refresh, cache-invalidation, and audit behavior continues
- **AND** the model refresh scheduler is woken without waiting for its periodic interval
