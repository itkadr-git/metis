# Spec Delta

## ADDED Requirements

### Requirement: Gemini dashboard separates saved accounts from model setup

The pilot dashboard SHALL preview the selected source only after successful enrollment. It MUST verify the project label, declared API billing mode and exact public model against the original selection before offering a distinct confirmation. The operator MAY finish with the saved account alone. Only an explicit action on a current preview SHALL submit its single-use reference. The dashboard MUST distinguish preparation from client access and generation.

#### Scenario: An administrator reviews the selected model

- **WHEN** enrollment succeeds and the preview matches the selected project, billing mode and `gemini/<slug>`
- **THEN** the panel shows these values, the saved account and a choice to prepare the source or finish
- **AND** only a matching prepared result reports success and no second Google sign-in starts

#### Scenario: A preview expires or the form is closed

- **WHEN** the five-minute offer expires, the form closes, the provider changes or the administrator loses access
- **THEN** old references and late replies cannot enable a new confirmation
- **AND** the browser keeps references out of displayed data, URLs, persistent storage and query caches

### Requirement: Gemini setup failures preserve enrollment context

The dashboard MUST keep the saved account outcome visible when source preparation fails, show localized recovery without server diagnostics and distinguish a refused change from an unknown outcome. Neither a failed request nor a refresh SHALL resubmit confirmation. A recoverable refusal MUST require a fresh preview and a new explicit action before retrying.

#### Scenario: A conflict or assignment blocks preparation

- **WHEN** the source is disabled, conflicts with a mapping or is assigned to a client
- **THEN** the operator sees the reason alongside the saved account and can request a new preview without signing in again

#### Scenario: A response cannot be trusted

- **WHEN** a preview differs from the original selection, confirmation returns the wrong model or the connection is lost
- **THEN** no unverified model or success is displayed and no automatic write occurs
