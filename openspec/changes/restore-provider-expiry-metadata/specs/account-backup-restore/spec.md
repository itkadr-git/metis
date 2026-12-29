## ADDED Requirements

### Requirement: Restored provider access expiry belongs to the imported record

A version-1 restore SHALL apply the supplied access expiry or store null when the field is absent, on both insertion and replacement. Successful compensation SHALL restore the previous expiry together with the original project and grant. Restoring an account from another store MUST NOT transfer that store's model confirmations.

#### Scenario: An older document replaces an existing identity

- **WHEN** a provider record without access expiry or project replaces a row carrying both
- **THEN** the restored identity has null expiry and project, and the old project no longer qualifies for model selection
- **AND** retrying the import updates the same identity without adding a duplicate

#### Scenario: Verification fails after replacing an access expiry

- **WHEN** restore clears an omitted expiry and subsequent verification fails
- **THEN** successful rollback reinstates the previous expiry and project for that account

#### Scenario: A project is transferred between stores

- **WHEN** a Gemini record with an explicit expiry and project is restored into a new store with a matching encryption key
- **THEN** the new record retains that expiry and project, but the model remains unavailable until the target independently approves the project and confirms its catalog
