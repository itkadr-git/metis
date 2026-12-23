## MODIFIED Requirements

### Requirement: The supervisor routes attempts by the record's provider

The supervisor SHALL use the xAI worker for `grok` and the ChatGPT worker for `openai`. The browser allowlist SHALL be limited to the corresponding provider's hosts; the launcher SHALL pass that set as `RB_ALLOWED_HOSTS` with `RB_ALLOW_ANY=0`. An unavailable provider MUST NOT be dispatched.

#### Scenario: The supervisor routes by provider

- **GIVEN** a Grok record and an OpenAI record
- **WHEN** attempts start for both
- **THEN** the Grok attempt uses the xAI worker and xAI hosts and the OpenAI attempt uses the ChatGPT worker with the default allowlist

### Requirement: The autologin import carries an explicit provider

Import SHALL accept `openai` (default) or `grok` and pass the provider through to new records. Grok SHALL allow omission of the 2FA secret; OpenAI SHALL require it. A match under a different provider SHALL reject the batch before mutation, naming the two providers for recognized identities. Unknown provider values and credentials MUST NOT be echoed.

#### Scenario: A Grok batch creates Grok records

- **GIVEN** a Grok import of `email;password` lines
- **WHEN** the import runs
- **THEN** each created record carries the `grok` provider, its stored credentials omit the TOTP secret, and the records join the login queue

#### Scenario: A cross-provider match conflicts explicitly

- **GIVEN** a record that already exists under `openai`
- **WHEN** a Grok import matches the same record
- **THEN** the batch fails with HTTP 409 and an explicit error naming both providers; the record keeps its provider and credentials
- **AND** earlier lines of the batch and accompanying SMS links have not been applied
