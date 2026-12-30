# Spec Delta

## ADDED Requirements

### Requirement: Provider account owner migration is additive and linear

The provider account owner migration MUST follow the current single head and add only nullable `owner_user_id`, its dashboard-user foreign key with `ON DELETE SET NULL`, and its lookup index. Upgrade MUST preserve existing rows with NULL ownership. Downgrade MUST remove only the added index, foreign key and column while preserving provider account identities and credentials.

#### Scenario: Upgrade and downgrade preserve provider accounts

- **GIVEN** a database at the preceding head with a stored provider account
- **WHEN** the owner migration upgrades and later downgrades
- **THEN** the account and credentials remain present
- **AND** upgrade exposes a nullable indexed owner with the declared delete action and downgrade removes that owner metadata

#### Scenario: Owner migration is idempotent

- **WHEN** upgrade runs against a database where the owner column and index already exist
- **THEN** it completes without duplicating or rewriting the owner metadata
