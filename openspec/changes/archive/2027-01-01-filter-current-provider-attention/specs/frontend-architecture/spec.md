## MODIFIED Requirements

### Requirement: Pool attention shows the recovery action for each account group

The pool summary SHALL report ChatGPT reauthentication as ready, pending, stopped, or missing complete credentials using the existing planner gates. It SHALL count each Grok account once if its lifecycle requires reauthentication or if its active grant has a current catalog rejection or a known expiry at or before the overview time. Responses and UI MUST NOT expose credentials or private error bodies.

#### Scenario: Automatic and waiting records are visible

- **WHEN** reauth-required ChatGPT accounts are eligible now, queued, active, cooling down, halted, ambiguous, or missing complete credentials
- **THEN** the summary reports the corresponding ready, pending, stopped and missing counts through the existing planner gates

#### Scenario: Grok grant rejection is visible despite active lifecycle

- **GIVEN** a Grok account is locally active
- **WHEN** its latest catalog attempt for the current grant is `reauth_required`
- **THEN** the pool counts it as requiring reauthentication and the operator sees the recovery action

#### Scenario: A Grok rejection is no longer actionable

- **WHEN** an account is paused, banned or retired, or its last refresh is newer than the rejected catalog attempt
- **THEN** that attempt alone contributes no reauthentication count, matching the provider setup view

#### Scenario: An active Grok grant expires after successful discovery

- **WHEN** an overview is collected at or after the grant deadline
- **THEN** the account counts once even if its last catalog attempt succeeded or another reason also applies
- **AND** a missing deadline, a future deadline or expiry alone on a paused account does not add a recovery request

#### Scenario: Operator opens the recovery surface

- **WHEN** the pool attention card is displayed
- **THEN** links open the existing accounts page and the existing autologin panel without creating a second recovery implementation
- **AND** positive Codex reauthentication, rate-limit and subscription expiry counts and Grok reauthentication counts link to their matching account filters for authorized operators
