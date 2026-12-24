## ADDED Requirements

### Requirement: Provider migrations are safe to replay over existing schema objects

Provider account, model-capability, source-binding, cache-measurement, Grok-attribution and Grok-billing migrations SHALL create only missing tables, columns and indexes. Replaying them over a schema that already contains those objects MUST NOT fail, duplicate objects or rewrite existing data. Existing Grok request-log references MUST retain their values; backfill applies only to rows where the reference is NULL.

#### Scenario: Legacy replay reaches current head

- **WHEN** a database already contains the current provider tables, columns and indexes and the migration runner replays legacy revisions to current head
- **THEN** every provider revision completes without an already-exists error
- **AND** existing references and account data remain unchanged

#### Scenario: A Grok account lacks a request-log reference

- **WHEN** the attribution migration runs over a Grok provider account whose reference is NULL
- **THEN** it assigns one unique reference to that row without changing references already assigned to other rows
