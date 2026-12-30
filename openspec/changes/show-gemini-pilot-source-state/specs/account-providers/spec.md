# Spec Delta

## ADDED Requirements

### Requirement: Gemini pilot account rows report current project setup

The account list SHALL expose `geminiSetup` only to a currently authorized pilot administrator for an enrolled Gemini account matching the permitted subject and project. The read-only summary SHALL contain the display label, API billing mode, setup status and only enabled, compatible model names confirmed for the current grant and permitted by policy. The reserved Gemini record MUST keep its Google subject private. Reading the list MUST NOT send provider requests or modify access.

#### Scenario: An administrator checks the saved account

- **WHEN** a signed-in pilot administrator opens or reloads the account list before and after preparing a project model
- **THEN** the matching row distinguishes enrollment alone from configured public models and identifies the project and API billing mode
- **AND** the summary omits private identifiers, credentials, raw metadata and unapproved models

#### Scenario: A prerequisite is lost

- **WHEN** an account is paused, needs reauthentication, lacks current catalog evidence or has a disabled or incompatible source
- **THEN** its setup reports the applicable reason with no configured model names
- **AND** another provider, project, manual record, unapproved administrator or ordinary server cannot inherit the pilot summary

#### Scenario: Permission changes during a read

- **WHEN** the administrator, owner or approval changes while the summary is being assembled
- **THEN** the old authority cannot release the pending model list

### Requirement: The Gemini dashboard reconciles confirmation with stored state

After a submitted Gemini setup request settles, the dashboard SHALL refresh the account list even when the response is lost. The authorized row SHALL show localized setup details separately from account lifecycle and client key access. A stale, malformed or unauthorized summary MUST NOT assert a configured model. Recovery SHALL NOT automatically resubmit setup or sign-in.

#### Scenario: The confirmation reply is lost

- **WHEN** the server saves a model but the response fails in transit
- **THEN** the saved account and current model are visible after dismissing the dialog and after a reload without another confirmation
- **AND** model setup does not imply client assignment or successful generation
