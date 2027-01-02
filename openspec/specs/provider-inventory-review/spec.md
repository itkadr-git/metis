## Purpose

Let an operator compare the published Google AI profile list with a Gemini account inventory before requesting owner authorization.

## Requirements

### Requirement: Offline inventory review takes explicit metadata only

`codex-lb gemini-review` SHALL require `--registry` and `--accounts`. Each input MUST be a bounded UTF-8 JSON document from a regular file or, for at most one input, standard input via `-`. The command MUST reject invalid schemas and duplicate JSON keys, read only the supplied metadata, and finish without contacting services, opening a database, changing accounts or writing files.

#### Scenario: An operator provides a registry and a Gemini list

- **WHEN** the registry contains `company_id` and `accounts` with `n`, `account`, `bridge`, `url` and `label`, and the account list uses the Gemini-filtered provider list schema
- **THEN** the review accepts up to 1,000 entries and 1 MiB per document and treats bridge addresses solely as data
- **AND** profile numbers are unique positive integers matching their account numbers

#### Scenario: An input is unsafe or inconsistent

- **WHEN** an input is unreadable, oversized, malformed, contains unexpected fields, conflicting profile numbers, repeated account keys or a different provider
- **THEN** the command exits unsuccessfully with a bounded error identifying the affected input and no partial report or supplied values

### Requirement: Profile hints never establish identity or access

The command SHALL partition every profile number exactly once into unusable label, ambiguous, missing counterpart or candidate for owner review. A candidate MUST have a unique matching email on both sides. A match MUST NOT establish ownership, API project approval, billing consent or serving eligibility. Text and JSON reports SHALL include counts and sorted profile numbers without addresses, account keys, subjects or URLs.

#### Scenario: An address occurs more than once

- **WHEN** multiple source labels or multiple Gemini accounts share a normalized address
- **THEN** every affected profile is listed as ambiguous regardless of account state

#### Scenario: A single match is found

- **WHEN** a label and a stored email differ only in letter case or surrounding spaces
- **THEN** the report groups the candidate by the stored account state for manual verification
- **AND** dots and plus suffixes remain significant

#### Scenario: Labels or email fields are unusable

- **WHEN** a profile label cannot be compared as an email or a target account lacks a usable email
- **THEN** the report separates unusable labels and counts uncomparable target rows, without falling back to names, account keys or profile numbers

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

### Requirement: Accounts shows the local Gemini Web inventory separately

The normal Gemini view SHALL let a signed-in preset administrator with full account and conversation read permissions browse locally imported web profiles by number and email. It MUST distinguish their count, import time and unverified sign-in state from API accounts, current issues and model availability. The view MUST NOT contact a provider or the old service, initiate sign-in, or persist searches.

#### Scenario: An administrator reviews transferred profiles

- **GIVEN** 52 imported web profiles and no saved Gemini API accounts
- **WHEN** the administrator opens Accounts and selects Gemini
- **THEN** the view shows 52 web profiles separately from zero API records, with localized sign-in status and accessible pagination
- **AND** searching for a profile number or address filters the visible rows without changing either inventory count or putting the search in the URL

#### Scenario: Access changes during a read

- **WHEN** the user signs out, the principal changes, a required permission narrows, or the administrator leaves the Gemini inventory
- **THEN** the old rows disappear and a late response cannot restore them in the new view
- **AND** other provider and issue views do not request the web inventory

#### Scenario: A reload fails

- **WHEN** the server refuses a web inventory request, returns invalid data or cannot be reached
- **THEN** the administrator sees a localized failure and retry action without prior rows or a misleading zero
- **AND** successful empty results, no search matches and an independent API inventory failure remain distinguishable
