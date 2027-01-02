## MODIFIED Requirements

### Requirement: Imported Gemini Web profiles are independently readable

The dashboard SHALL expose the local Gemini Web inventory only to signed-in preset administrators with full account and conversation read permissions. It SHALL return a non-cacheable list ordered by original number with email and import time. Metadata-only reads SHALL retain the unverified status. An explicit session snapshot SHALL report the current worker's registry presence and one local state per profile. A profile MUST NOT imply a routable model or Gemini API enrollment.

#### Scenario: The original registry is gone

- **WHEN** an administrator reads the inventory after the source has been removed and the application reopened
- **THEN** Metis returns the transferred profiles solely from its database, separately from any Gemini API records
- **AND** the response omits the organization and bridge details

#### Scenario: A rollback would discard profiles

- **WHEN** the downgrade reaches the profile table
- **THEN** an empty table can be removed and re-created, but a populated table blocks the downgrade and retains all profiles

#### Scenario: An administrator requests a session snapshot

- **WHEN** the request includes `includeSessions=true`
- **THEN** the worker SHALL distinguish disabled tracking, missing sessions, current idle and busy sessions, expiry, loss of confirmation, closing and failed cleanup
- **AND** a positive state requires the matching organization, profile number, address, current grant and original transport
- **AND** reading MUST NOT mutate session state, request a model, contact the provider or expose client, grant or error details

### Requirement: Accounts shows the local Gemini Web inventory separately

The normal Gemini view SHALL let a signed-in preset administrator with full account and conversation read permissions browse locally imported web profiles by number, email and local session state. It MUST distinguish their count, import time and sign-in state from API accounts, current issues and model availability. The view MUST NOT contact a provider or the old service, initiate sign-in, or persist searches.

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

#### Scenario: The administrator filters a snapshot

- **WHEN** a session snapshot is displayed
- **THEN** the view SHALL identify the local scope and update time, explain disabled tracking and allow filtering by the displayed states
- **AND** state totals SHALL count each web profile once across all pages and remain independent of text search
