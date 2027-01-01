## MODIFIED Requirements

### Requirement: Current provider issues open the matching account records

Accounts SHALL filter the authorized inventory by reauthentication, rate limit, exhausted quota, expired Codex subscription (UTC), blocked account or model source problem. Each account SHALL count once in the union. Saved counts SHALL remain independent. Historical login attempts, manual pauses and automatic Grok renewal progress alone MUST NOT count as current problems.

#### Scenario: An operator selects a reason

- **WHEN** the operator selects a current issue count
- **THEN** the page shows only that group's rows, clears previous search, plan, status and bulk selection, and keeps the reason in the URL
- **AND** subsequent text search narrows the current group, clearing the reason returns to the provider inventory and switching providers clears the reason
- **AND** no automatic sign-in, arbitrary Codex selection or credit check starts from opening the group

#### Scenario: Reasons overlap

- **GIVEN** one Codex account with both an expired subscription and a reauthentication requirement and one rate-limited Codex account
- **WHEN** the records are classified
- **THEN** the union contains two rows, and the reauthentication, expiration and rate-limit filters each contain one row
- **AND** the stored lifecycle determines the overview match when distinct from the displayed quota status

#### Scenario: Active provider with incomplete setup

- **WHEN** an active provider row has a current setup rejection or a disabled or unconfigured source
- **THEN** the page separates reauthentication from source configuration and shows the applicable reason for that provider
- **AND** hidden Gemini setup, an ongoing synchronization and inactive historical rows do not contribute source failures

#### Scenario: Grok renewal progress is selectable

- **WHEN** the operator opens `issue=renewing` or `issue=retry` for Grok
- **THEN** only matching active rows appear, with separate progress counts outside the attention union and a read-only refresh action
- **AND** waiting rows show the earliest retry time and neither progress nor manual sign-in offers catalog synchronization

#### Scenario: Inventory becomes incomplete

- **WHEN** the page lacks the required data or the operator loses access
- **THEN** it withholds incomplete counts, hides inaccessible rows and keeps the current error and recovery affordance visible
- **AND** an empty issue group cannot fall back to showing or selecting healthy records
