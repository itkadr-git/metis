## ADDED Requirements

### Requirement: Gemini API consent uses an explicit project and model

An explicitly assembled Gemini API pilot SHALL advertise onboarding only to authenticated preset administrators with full account write access and a bound HTTPS dashboard session. The default assembly MUST omit the offer and dedicated routes. The add dialog SHALL accept only a server-provided project label and a model offered for that project. It MUST distinguish API billing from subscriptions and require fresh, explicit consent for catalog discovery after any selection change.

#### Scenario: An administrator chooses a project

- **WHEN** a signed-in administrator selects Gemini API in the add dialog
- **THEN** the form offers approved projects and their models, displays the selected billing mode and asks for permission to check the catalog
- **AND** neither the form nor its submission collects a manual account key, provider credentials or a Google project identifier

#### Scenario: The choice changes

- **WHEN** the administrator changes project, model or provider, closes the dialog or loses access
- **THEN** earlier consent cannot start another attempt and a late response cannot redirect the operator

#### Scenario: The server has no pilot

- **WHEN** the current provider list omits the offer or contains only a historical Gemini row
- **THEN** no dedicated action or request is made and existing provider controls remain available

### Requirement: Gemini pilot handoff stays bound to its approved session

An approved pilot SHALL resolve a short-lived opaque project reference against the initiating administrator's current policy. It MUST bind the selected model and verified Google owner to that session, reject replays and recheck approval before enrollment. The browser MUST receive only a trusted Google authorization link and a safe outcome. The callback query MUST stay out of application access logs and traces. Enrollment MUST NOT assign client keys or send generation requests.

#### Scenario: One administrator confirms and completes the check

- **WHEN** a matching Google reply returns before expiry and the selected project still permits the model
- **THEN** a single enrollment is committed and audited, and the dashboard reports the catalog check separately from client access

#### Scenario: The account, session or permission changes

- **WHEN** a second session presents a reference, the owner differs, policy changes or the reply is repeated
- **THEN** the attempt cannot write an account or initiate another exchange with the same code
- **AND** the dashboard reports a fixed message without upstream diagnostics or credentials
