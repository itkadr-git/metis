## ADDED Requirements

### Requirement: Restored projects require their own local model confirmation

Restoring a different or missing project for a provider account SHALL invalidate previous local model confirmation for that identity, even when the restored refresh time is identical. A compensating rollback MUST reinstate the prior project and its local confirmation together.

#### Scenario: A legacy or different project is restored

- **WHEN** a restore changes the project or omits the project on an existing account
- **THEN** the restored identity SHALL carry the new project or null and its old catalog SHALL be ineligible
- **AND** unrelated identities SHALL retain their evidence

#### Scenario: Verification fails after replacing a project

- **WHEN** verification fails and compensation succeeds
- **THEN** the original account and catalog evidence SHALL be usable under the original project
