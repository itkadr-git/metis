## ADDED Requirements

### Requirement: Cursor sign-in offers direct browser approval

Both Cursor connection entry points SHALL offer browser approval without requiring a typed key, password or local ID. The operator SHALL see that a personal key is created in Cursor, how to revoke it and whose plan is used. Manual key import SHALL remain a separate explicit choice. Only a validated HTTPS Cursor login destination MAY open, with no referrer or opener access.

#### Scenario: Owner confirms in the browser

- **WHEN** an operator chooses browser login from either Cursor form
- **THEN** the form displays the confirmation link, pending state and cancellation option, polls at the server interval, and refreshes the account list and shows the verified result on success
- **AND** the UI never asks for a vendor password or writes the flow to browser storage

#### Scenario: Invalid approval links never begin polling

- **WHEN** a start response contains an invalid challenge, malformed UUID, control character, unexpected parameter or untrusted destination
- **THEN** the UI rejects the link before displaying it or polling, cancels the attempt and offers a retry

#### Scenario: Switch, close or decline

- **WHEN** the operator changes the method or service, closes the form, or cancels an attempt
- **THEN** timers stop, pending attempts are cancelled and late start or poll results cannot restore a link or report success

#### Scenario: The flow expires or cannot start

- **WHEN** the server reports a missing flow, SDK unavailability or an upstream failure
- **THEN** safe localized feedback and an explicit retry or personal-key alternative are available
