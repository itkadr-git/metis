## ADDED Requirements

### Requirement: Accounts exposes provider navigation and saved counts

Accounts SHALL offer an accessible provider selector above the account lists for administrators with inventory access. It SHALL show all records, ChatGPT / Codex and every registered provider with stored counts derived from the corresponding authorized lists. Counts MUST NOT imply routing or client availability. Provider selection SHALL survive reload and browser history, preserve existing selection and sign-in links, and MUST NOT start authentication or model requests.

#### Scenario: An administrator switches provider

- **GIVEN** 224 Codex records, one Grok record and an empty Gemini inventory
- **WHEN** an administrator opens Accounts
- **THEN** the selector shows 225 total, 224 Codex, one Grok and zero Gemini above the lists
- **AND** choosing Grok shows only Grok, without Codex details, routing diagnostics or usage-reset-credit requests
- **AND** returning to Codex restores the selected account if still present

#### Scenario: Search and history

- **WHEN** the administrator searches by displayed identity and switches providers
- **THEN** only matching records from the selected scope are listed, and the saved counts stay independent of the search
- **AND** search text stays out of URLs and persistent preferences, while the provider remains in the URL
- **AND** an unknown provider parameter safely falls back to the default view

#### Scenario: Searching does not select other accounts

- **WHEN** a search excludes the currently displayed Codex account
- **THEN** the page MUST NOT automatically select or request reset credits for another matching account until the operator chooses it

#### Scenario: An alias is changed while searching

- **WHEN** a successful Codex alias update removes the edited account's only match with the search
- **THEN** the search clears and the edited record stays selected

#### Scenario: Partial or inaccessible inventory

- **WHEN** an inventory is pending, inaccessible or fails to refresh
- **THEN** the page MUST NOT present an unknown count as zero or publish a complete total
- **AND** cached provider rows and counts are hidden after permission loss or retrieval failure, other authorized accounts remain accessible, and a failed read offers retry

### Requirement: Provider views explain the next available action

A provider-only view SHALL display that provider's applicable actions and distinguish an empty inventory, no search matches and unavailable onboarding. Only the currently authorized and offered provider flow MAY be opened from the selected group. Legacy rows remain readable under the existing permissions.

#### Scenario: Gemini is visible but enrollment is unavailable

- **GIVEN** the dashboard has no Gemini enrollment offer
- **WHEN** an administrator selects Gemini with no stored Gemini records
- **THEN** the view names Gemini, explains that adding it is unavailable here and omits unrelated Grok and Cursor actions

#### Scenario: The selected group offers enrollment

- **WHEN** an authorized writer opens the add action in a specific supported group
- **THEN** the form opens on that provider, preserving all existing onboarding checks and explicit user actions
- **AND** switching groups cannot carry checked Codex rows or pending destructive confirmations to another provider
