## ADDED Requirements

### Requirement: Gemini enrollment failures identify the recovery action

The Gemini API pilot SHALL preserve the reason for a changed dashboard session or unavailable approved route across owner verification and catalog discovery. The dashboard SHALL show localized guidance for known session, route, owner, project, model, quota and frequency failures. It MUST NOT display raw diagnostics, automatically restart sign-in or report a saved account on failure.

#### Scenario: An authorization check changes during sign-in

- **WHEN** Metis detects a session or route change during a protected enrollment step
- **THEN** the dashboard reports the corresponding cause rather than a different project or storage problem
- **AND** the attempt stops without a committed grant

#### Scenario: An operator recovers from a catalog refusal

- **WHEN** the provider rejects the grant or project, denies the selected model, reports a quota limit or throttles requests
- **THEN** the dialog explains the corresponding next action in the current locale
- **AND** refreshing choices clears consent and does not start another sign-in

#### Scenario: Project loading or confirmation fails

- **WHEN** a recognized session or capacity error occurs during project loading, or an unknown error occurs during confirmation
- **THEN** the dialog shows a fixed localized explanation and never interpolates the returned message, code or details
