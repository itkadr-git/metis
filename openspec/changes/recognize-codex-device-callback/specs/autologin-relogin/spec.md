## ADDED Requirements

### Requirement: Codex device callback completion is recognized

The ChatGPT autologin classifier SHALL treat `/deviceauth/callback` as a device authorization path. When that page carries the existing sign-in success text and no credential form, it SHALL produce `device_done` and the flow SHALL await the owned token poll. A callback without success text SHALL NOT complete sign-in through this rule.

#### Scenario: Signed-in callback waits for the token

- **GIVEN** the device callback page reporting `Signed in to Codex`
- **WHEN** the flow evaluates the completed authorization
- **THEN** it returns the existing `await_token` action without another credential entry

#### Scenario: Non-success callback does not complete

- **GIVEN** a device callback without sign-in success text
- **WHEN** the classifier evaluates it
- **THEN** it does not report `device_done` through the callback success rule
