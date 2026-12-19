## ADDED Requirements

### Requirement: Images host follows current account model coverage

The Images adapter SHALL select its internal Responses host from current API-enabled subscription models that support image input. It SHALL NOT require a withdrawn catalog slug when another eligible model is available. When authoritative account coverage is available, the selected host SHALL have at least one covered account; for an account-scoped API key, that account SHALL be within the key's assignments.

#### Scenario: Legacy host is absent from the current catalog

- **GIVEN** `gpt-5.5` is unavailable and an API-enabled newer model supports image input on an eligible account
- **WHEN** a client calls `/v1/images/generations`
- **THEN** the internal Responses request uses the newer eligible model
- **AND** the public response and usage accounting retain the requested `gpt-image-*` model

#### Scenario: Account-scoped key requires covered host

- **GIVEN** authoritative model coverage and an API key assigned to a subset of accounts
- **WHEN** the newest image-capable model has no account within that subset
- **THEN** the adapter selects another image-capable model covered by the assigned accounts
