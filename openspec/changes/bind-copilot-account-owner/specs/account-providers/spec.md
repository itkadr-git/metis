# Spec Delta

## ADDED Requirements

### Requirement: Provider account ownership can be bound to a dashboard user

A provider account MAY store a nullable `owner_user_id` for the dashboard user authorized to resume its operations. Existing rows remain ownerless and user deletion sets this field to NULL. Upsert SHALL preserve the owner by default. Owner-scoped lookup MUST match provider, account key and exact owner; other identity fields SHALL NOT establish ownership.

#### Scenario: Two dashboard users cannot inherit each other's account

- **GIVEN** user A owns a stored Copilot provider account and user B does not
- **WHEN** each user performs an owner-scoped lookup for that account
- **THEN** A receives the account and B receives no account
- **AND** matching the account key, email or GitHub subject alone does not change the result

#### Scenario: Existing rows and user deletion preserve credentials

- **GIVEN** a historical provider account without an owner and a new account owned by user A
- **WHEN** migrations run or user A is deleted
- **THEN** the historical row remains ownerless and the new row's owner becomes NULL
- **AND** credentials and the provider/account identity remain stored

### Requirement: Provider account owner metadata remains backup-compatible

Backup version 1 SHALL preserve the optional owner and accept historical documents without it, storing NULL for that field on restore.

#### Scenario: Legacy backup restores ownerless metadata

- **WHEN** a version 1 backup document omits `owner_user_id`
- **THEN** restore accepts the document and stores NULL for the owner
- **AND** a document containing the optional owner preserves it when the referenced user exists

#### Scenario: Backup restores without the referenced dashboard user

- **WHEN** a backup names an owner who is absent on the target installation
- **THEN** restore stores NULL for that owner instead of failing the foreign key
- **AND** the provider account and credentials are restored
