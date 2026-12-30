# Spec Delta

## ADDED Requirements

### Requirement: Copilot usage migration is additive and preserves sessions

The Copilot usage migration MUST follow the session migration and add only nullable input/output/cache token, premium-request cost, nano-AIU and usage-observation columns to `copilot_sessions`. Existing session, account, ownership and credential rows MUST be preserved. Repeated upgrade MUST NOT rewrite existing metrics, and downgrade MUST remove only the added usage columns.

#### Scenario: Existing sessions remain unknown until observed

- **GIVEN** a session before the usage migration
- **WHEN** upgrade runs and is repeated
- **THEN** the session remains bound to its owner and all new usage fields remain null until a real metrics snapshot is stored

#### Scenario: Downgrade retains the session

- **WHEN** downgrade returns to the session migration
- **THEN** only the usage columns are removed and the session, owner, account and credential rows remain present
