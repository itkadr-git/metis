## ADDED Requirements

### Requirement: Operators decide each email-code recovery

The console SHALL present current email challenges for uniquely matched Codex accounts needing reauthentication as a separate group. It SHALL offer account-bound reauthentication through the provider's own page and confirmation before manual pool removal. Grouping SHALL NOT change account status, issue another sign-in, or collect email codes in Metis. An ambiguous identity SHALL NOT receive a targeted action.

#### Scenario: An operator chooses a single recovery

- **WHEN** the operator selects an account in the email-code group and requests verification
- **THEN** the existing OAuth dialog targets that account and the operator can complete verification with the provider
- **AND** after successful reauthentication the account leaves the group

#### Scenario: A previous challenge belongs to a working account

- **WHEN** a stale email challenge belongs to an active or rate-limited pool account
- **THEN** it stays out of current email recovery and the console retains its history

#### Scenario: An email challenge is still open

- **WHEN** an operator selects a record with an open browser waiting for email verification
- **THEN** the group offers to end the wait, keeping new authorization and removal unavailable until the browser has closed

#### Scenario: The operator declines removal

- **WHEN** the operator cancels confirmation for a single pool account
- **THEN** no deletion request is sent
