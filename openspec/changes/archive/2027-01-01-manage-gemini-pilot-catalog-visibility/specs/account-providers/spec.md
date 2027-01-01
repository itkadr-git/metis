## ADDED Requirements

### Requirement: Gemini pilot administrators manage catalog visibility from the account row

The HTTPS pilot dashboard SHALL offer the catalog dialog only on active configured Gemini enrollments with current administrator, account, key-read and key-assignment permissions. It SHALL use only existing client keys and prepared public model names. The dialog MUST separate temporary private discovery from ordinary assignments, generation and spending. Opening the form MUST NOT grant access, alter client policy or call Google.

#### Scenario: An administrator chooses a model for one client

- **WHEN** the administrator selects a key and model and requests a preview
- **THEN** the panel checks the returned project label, billing mode, public name and five-minute preview against the choice
- **AND** only an explicit confirmation of that review can enable private discovery for up to fifteen minutes

#### Scenario: Access or selection changes

- **WHEN** the operator changes the choice, closes the dialog, loses eligibility or receives a mismatched or expired preview
- **THEN** the previous review and late responses cannot confirm a grant
- **AND** the panel keeps references out of displayed data, URLs, persistent storage and query caches

#### Scenario: An operator withdraws visibility

- **WHEN** an administrator selects an existing key, including after reopening the dialog, and explicitly confirms withdrawal
- **THEN** the dashboard requests key-wide pilot revocation separately from model preview and reports the verified outcome
- **AND** a missing or untrusted mutation reply shows an unknown outcome without automatic retry

#### Scenario: The operator checks private discovery

- **WHEN** the selected grant is confirmed
- **THEN** the localized panel identifies the client, model, time limit and private catalog path for verification using the client
- **AND** an ordinary installation or unauthorized view exposes no pilot control or additional key inventory request
