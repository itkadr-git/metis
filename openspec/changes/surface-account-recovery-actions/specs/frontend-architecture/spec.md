## ADDED Requirements

### Requirement: Pool attention shows the recovery action for each account group

The pool summary SHALL report ChatGPT reauthentication as ready, pending, stopped, or missing complete credentials using the existing planner gates. It SHALL count Grok reauthentication from lifecycle or latest catalog attempt, including locally active rows. Responses and UI MUST NOT expose credentials or private error bodies.

#### Scenario: Automatic and waiting records are visible

- **WHEN** reauth-required ChatGPT accounts are eligible now, queued, active, cooling down, halted, ambiguous, or missing complete credentials
- **THEN** the summary reports the corresponding ready, pending, stopped and missing counts through the existing planner gates

#### Scenario: Grok grant rejection is visible despite active lifecycle

- **GIVEN** a Grok account is locally active
- **WHEN** its latest catalog attempt is `reauth_required`
- **THEN** the pool counts it as requiring reauthentication and the operator sees the recovery action

#### Scenario: Operator opens the recovery surface

- **WHEN** the pool attention card is displayed
- **THEN** links open the existing accounts page and the existing autologin panel without creating a second recovery implementation

### Requirement: Pool attention remains compact and localized

The existing account, attention and capacity groups SHALL remain readable on narrow and wide screens. New recovery labels and actions SHALL be localized in every shipped locale, and zero-valued groups SHALL NOT imply that an automatic attempt is running.

#### Scenario: Narrow pool summary

- **WHEN** an operator views the summary on a narrow viewport
- **THEN** reason labels, counts and actions wrap without horizontal page overflow

#### Scenario: No automatic attempt is eligible

- **WHEN** every reauth-required account lacks complete sign-in credentials
- **THEN** the UI reports missing credentials and a zero ready count rather than claiming that automatic recovery has started
