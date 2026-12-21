## ADDED Requirements

### Requirement: Deleted or deactivated OpenAI accounts stop automatic sign-in

An OpenAI authentication page reporting that the account has been deleted or deactivated SHALL map to the existing `account_blocked` terminal error. The attempt SHALL fail permanently with the existing halt semantics and SHALL NOT retry credentials automatically.

#### Scenario: Deleted account halts auto-relogin

- **GIVEN** an OpenAI authentication error stating that the account was deleted or deactivated
- **WHEN** the autologin flow evaluates the page
- **THEN** it returns `account_blocked` and the record is halted without another automatic sign-in attempt
