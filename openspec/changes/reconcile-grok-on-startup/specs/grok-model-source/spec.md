## ADDED Requirements

### Requirement: Stored active Grok accounts enter catalog discovery after an upgrade

After application startup, each active stored Grok account with no recorded discovery attempt MUST enter the existing bounded catalog discovery exactly once per account. It MUST use its saved grant and current support, MUST NOT select or replace a manual or disabled source, and MUST preserve the last successful inventory on provider failure. Operator preview and confirmation MUST remain available for configuration changes.

#### Scenario: An account predates the catalog implementation

- **GIVEN** an active stored Grok account has no discovery attempt, model inventory, source binding or managed source
- **WHEN** startup catalog discovery confirms its current grant
- **THEN** the gateway publishes one managed source and its observed models without creating duplicates or assigning a key
- **AND** client catalogs can list only those confirmed models for an explicitly assigned key

#### Scenario: Provider or credential discovery fails

- **WHEN** the initial provider call fails or the saved grant is rejected or superseded
- **THEN** the gateway exposes the failure and the next safe action instead of a configured model list
- **AND** it does not switch to another account or Codex and preserves any existing valid inventory and operator configuration

#### Scenario: Manual source policy exists

- **WHEN** the stored pool contains a manual, conflicting or disabled source or an explicit binding
- **THEN** startup discovery MUST NOT choose a new owner or alter operator settings
- **AND** subsequent manual preview and confirmation retain their access boundaries
