## ADDED Requirements

### Requirement: Gemini pilot administrators can refresh a saved model catalog

The designated HTTPS pilot administrator SHALL be able to request one metadata-only check for the selected active, unexpired enrollment. A check MUST require explicit confirmation, a current session-bound row reference and the same approved owner, project and egress route. It MUST NOT start sign-in, generation, source configuration or client assignment. The ordinary installation MUST omit the action and route.

#### Scenario: An operator checks a saved account

- **WHEN** the administrator requests a catalog check on an eligible row
- **THEN** only that account is checked, and the dashboard reads back its stored setup and reports the permitted model count or an empty result
- **AND** the response and audit exclude raw provider diagnostics, private identifiers, credentials, pagination tokens and unapproved model names

#### Scenario: A selection becomes stale or loses authorization

- **WHEN** the selection is stale, the session, grant, route or approval changes, or a concurrent check owns the account
- **THEN** the operation cannot overwrite newer evidence or publish unauthorized results, and further pages require a fresh authority check
- **AND** a failure or cancellation releases the account for a later authorized check

#### Scenario: A catalog check returns a refusal or the reply is lost

- **WHEN** the check fails or the browser cannot determine its outcome
- **THEN** the dashboard re-reads the saved list and reports a localized reason or uncertain delivery without repeating the operation
- **AND** opening the page, changing filters and reloading the account list do not initiate checks
