## ADDED Requirements

### Requirement: Dashboard localization

The frontend SHALL provide complete English and Russian strings for the autologin route, including import separators, profile policy, queue states, browser controls, phone/SMS actions, and errors.

#### Scenario: Russian autologin page

- **WHEN** an operator selects Russian and opens `/autologin`
- **THEN** the autologin page uses Russian labels and preserves all dynamic placeholders

### Requirement: Lazy-loaded feature routes

The autologin page SHALL be lazy-loaded at `/autologin` and SHALL be available from advanced navigation on desktop and mobile layouts.

#### Scenario: Mobile navigation

- **WHEN** an operator opens the mobile navigation menu
- **THEN** the autologin entry opens `/autologin` and closes the menu
