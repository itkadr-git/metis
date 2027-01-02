## ADDED Requirements

### Requirement: Gemini Web profile transfer is an explicit atomic operation

`codex-lb gemini-web-import` SHALL validate the bounded registry and expected organization UUID. Preview MUST leave the database untouched. Applying a matching preview SHALL atomically store original numbers and normalized emails. The operation MUST NOT retain bridge URLs, read credentials, contact Google, require an API project or alter provider accounts. Reports and audit events MUST omit identities other than profile numbers.

#### Scenario: An operator provides inconsistent metadata

- **WHEN** addresses are invalid or duplicated, organizations differ, or the result would exceed 1,000 profiles
- **THEN** the entire batch is rejected

#### Scenario: An operator transfers a snapshot and repeats it

- **WHEN** an operator explicitly applies the reviewed batch twice, including concurrent submissions
- **THEN** each new assignment is stored once, only a change writes an aggregate audit event and an identical repeat has no effect
- **AND** profiles missing from a subsequent batch retain their numbers, emails and timestamps

#### Scenario: The source or destination changes

- **WHEN** the approved input fingerprint no longer matches, the organization changes, an address or number conflicts or a write fails
- **THEN** the operation fails without partially importing the batch or overwriting prior assignments

### Requirement: Imported Gemini Web profiles are independently readable

The dashboard SHALL expose the local Gemini Web inventory only to signed-in preset administrators with full account and conversation read permissions. It SHALL return a non-cacheable list ordered by original number with email, import time and an unverified status. A profile MUST NOT imply a working session, routable model or Gemini API enrollment.

#### Scenario: The original registry is gone

- **WHEN** an administrator reads the inventory after the source has been removed and the application reopened
- **THEN** Metis returns the transferred profiles solely from its database, separately from any Gemini API records
- **AND** the response omits the organization and bridge details

#### Scenario: A rollback would discard profiles

- **WHEN** the downgrade reaches the profile table
- **THEN** an empty table can be removed and re-created, but a populated table blocks the downgrade and retains all profiles
