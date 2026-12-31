## ADDED Requirements

### Requirement: Sign-in outcomes distinguish previous attempts from current recovery

Each stopped row and its detail SHALL show the same localized result from available steps, retries and diagnostics, explicitly noting an unsaved reason. Only a unique local link SHALL supply `poolStatus`. The console SHALL discard external status and `stopReason` claims, distinguish previous failures on active or limited accounts and offer a current recovery filter separate from queue categories.

#### Scenario: A stopped entry lacks an error string

- **WHEN** a parked entry has `email_code` and another halted entry has no saved step, failures or error
- **THEN** the first explains that verification by email is required and the second explains that retries stopped without a saved reason
- **AND** neither result is reported as successful based on a previous onboarding marker

#### Scenario: Historical and current rows share a step

- **WHEN** an active and a reauthentication-required account both have a past provider rejection
- **THEN** only the latter is offered in the current recovery filter and the active account's previous result remains readable

### Requirement: Email recovery supports reviewed multi-selection

A writer with access to the console SHALL be able to select multiple uniquely linked, inactive email-code recoveries and review them using the history-preserving pool removal dialog. A live attempt, a changed link, a recovered account or an ambiguous identity SHALL NOT be an eligible email group target.

#### Scenario: A selected wait becomes live

- **WHEN** an attempt becomes live while the removal list is being reviewed
- **THEN** the UI prevents deletion for that wait, even if its browser window is unavailable
- **AND** individual provider verification remains available for other eligible entries
