## MODIFIED Requirements

### Requirement: Dashboard accounts section shows account availability summary

The dashboard Accounts header and pool card SHALL use the same Codex snapshot for registered, active, eligible and unavailable counts. Unavailable MUST equal registered minus eligible. The card SHALL identify the provider and explain how eligible reauthentication sessions overlap active and sign-in counts. Historical sign-in records MUST NOT change availability.

#### Scenario: Mixed account states show registered, active, and unavailable counts

- **WHEN** a pool snapshot reports three accounts, one active, one paused and one rate limited
- **THEN** the header shows three registered, one active, one eligible and two unavailable

#### Scenario: Only normalized active accounts count as active

- **WHEN** a snapshot includes an active account, an exhausted account, a reauthentication warning and a deactivated account
- **THEN** only the stored active account contributes to the active count
- **AND** the reauthentication warning contributes to eligibility only when allowed by the server

#### Scenario: An active session still needs reauthentication

- **WHEN** 224 accounts include 184 active and 14 requiring sign-in, 11 of which are eligible
- **THEN** the header and card show 195 eligible and 29 unavailable, with 3 blocked by sign-in
- **AND** the card explains that 184 plus 11 gives 195 without counting historical warnings again

#### Scenario: Missing or inconsistent snapshot

- **WHEN** the pool summary is absent or its eligibility count is inconsistent with its total, active or sign-in counts
- **THEN** the UI keeps supported counts without inferring routing eligibility from badges or showing a contradictory breakdown

#### Scenario: Theme-aware colors match dashboard conventions

- **WHEN** the dashboard renders in light mode or dark mode
- **THEN** labels use muted foreground, registered uses foreground, eligible uses positive and unavailable uses negative styling
- **AND** the counts and explanation wrap at narrow widths in every shipped language

## ADDED Requirements

### Requirement: Operators can inspect current Codex eligibility groups

The unmasked accounts list SHALL expose `poolRoutable` from the same saved status and sign-in eligibility rule as the overview. The dashboard SHALL link positive Codex pool counts to current matching rows for authorized operators. Account, provider and automatic sign-in links MUST respect destination access. Opening a group MUST NOT select an arbitrary account, refresh credits, change routing or start a sign-in.

#### Scenario: Operator follows a count

- **WHEN** the operator opens a Codex total, active, eligible, unavailable, still eligible during reauthentication or unavailable until sign-in count
- **THEN** the Codex list shows that group and its current count, independently of other providers and the saved inventory totals
- **AND** search narrows the rows, reload preserves the group, switching provider or issue clears it and checked rows do not follow the switch

#### Scenario: Measurements or access change

- **WHEN** a selected group is empty, the account list lacks necessary eligibility data or access has been lost
- **THEN** the page distinguishes an empty group from an unavailable one and offers a way back without displaying unrelated rows
- **AND** masked responses and the stored overview account collection omit the new per-account decision
