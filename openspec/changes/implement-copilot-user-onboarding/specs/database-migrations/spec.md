# Spec Delta

## ADDED Requirements

### Requirement: Copilot OAuth configuration migration is additive and linear

The Copilot OAuth configuration migration MUST follow the provider account owner revision and add only nullable `dashboard_settings.copilot_oauth_client_id` and `dashboard_settings.copilot_required_organization`. It MUST NOT add environment settings. Upgrade MUST preserve existing settings and leave both values NULL. Downgrade MUST remove only those two columns.

#### Scenario: Connector configuration upgrades and downgrades safely

- **GIVEN** a database at the provider account owner revision
- **WHEN** the Copilot OAuth configuration migration upgrades and later downgrades
- **THEN** existing dashboard settings remain intact
- **AND** upgrade exposes nullable connector fields and downgrade removes only those fields

#### Scenario: Configuration migration is idempotent

- **WHEN** upgrade runs against a database where both connector columns already exist
- **THEN** it completes without duplicating or rewriting them
