## ADDED Requirements

### Requirement: Bounded recovery from Google sign-in identifier

When the OpenAI sign-in browser reaches `accounts.google.com/v3/signin/identifier`, the worker SHALL try the native OpenAI login page once per attempt. It SHALL NOT treat the Google identifier as a phone challenge or submit stored credentials there. If the Google identifier recurs, it SHALL report a distinct federated sign-in blocker.

#### Scenario: Federated identifier is mistaken for a phone challenge

- **WHEN** the worker reaches the Google identifier with a field for email or phone
- **THEN** it navigates once to the native OpenAI login page without requesting a phone number.

#### Scenario: Federated sign-in redirect recurs

- **WHEN** the worker encounters the Google identifier again after native recovery
- **THEN** it reports the federated sign-in blocker without submitting any credential or repeating recovery.
