## ADDED Requirements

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
