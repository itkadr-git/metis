## ADDED Requirements

### Requirement: Dashboard localization

The frontend SHALL provide complete English and Russian strings for the autologin console, including import separators, profile policy, queue states, browser controls, phone/SMS actions, and errors.

#### Scenario: Russian autologin console

- **WHEN** an operator selects Russian and opens automatic sign-in from the Accounts add-account chooser
- **THEN** the autologin console uses Russian labels and preserves all dynamic placeholders

### Requirement: Accounts autologin entry point

The autologin console SHALL be lazy-loaded from the Accounts add-account chooser and SHALL NOT have a separate desktop or mobile navigation entry. The legacy `/autologin` URL SHALL redirect to the Accounts page with the autologin console open. Closing the console SHALL leave the operator on Accounts and SHALL NOT cancel the server-side sign-in queue.

#### Scenario: Add account chooser opens autologin

- **WHEN** an authorized operator selects Add account and then Automatic sign-in
- **THEN** the autologin console opens in a scrollable dialog over the Accounts page
- **AND** the existing OAuth and auth.json import choices remain available

#### Scenario: Legacy autologin URL

- **WHEN** an authorized operator opens `/autologin`
- **THEN** the app redirects to `/accounts?autologin=1`
- **AND** the autologin console is open

#### Scenario: Mobile navigation

- **WHEN** an operator opens the desktop advanced menu or mobile navigation menu
- **THEN** no separate autologin entry is shown
