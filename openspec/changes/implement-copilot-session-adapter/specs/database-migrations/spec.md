# Spec Delta

## ADDED Requirements

### Requirement: Copilot session ownership migration is additive and linear

The Copilot session migration MUST follow the OAuth configuration revision and create only `copilot_sessions` with provider/account and dashboard-owner foreign keys, model, lifecycle and timestamps. Existing provider accounts and settings MUST be preserved. Downgrade MUST remove only the new session table.

#### Scenario: Session table upgrade and downgrade preserve accounts

- **GIVEN** a database at the OAuth configuration revision with an owner-bound provider account
- **WHEN** the session migration upgrades and later downgrades
- **THEN** the provider account and credentials remain present
- **AND** upgrade exposes owner-scoped sessions and downgrade removes only their records and table

#### Scenario: Session migration is idempotent

- **WHEN** upgrade runs against a database where `copilot_sessions` already exists
- **THEN** it completes without duplicating the table or rewriting existing sessions
