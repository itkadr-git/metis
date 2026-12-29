## ADDED Requirements

### Requirement: Gemini API enrollment commits one verified grant and complete catalog

Internal Gemini API enrollment SHALL require a fresh Google owner proof and separate, current approval for metadata discovery for that subject, project, selected native model and enrollment target. It MUST read the complete catalog over authorized egress before writing. It SHALL commit the encrypted grant, expiry, project and generation inventory together only if the selected model supports generation. It MUST NOT generate content, create a source, grant spending authority or assign client keys.

#### Scenario: An approved project lists the model

- **WHEN** a signed owner grant remains current and the selected generation model appears in a complete list
- **THEN** the account and accepted generation models are stored together under the same grant and project
- **AND** the internal result identifies the stored generation without exposing credentials

#### Scenario: Approval or discovery fails

- **WHEN** consent is absent, mismatched or withdrawn, access expires, discovery fails, the model is missing, or a write fails
- **THEN** the caller gets a fixed reason and the original account and catalog remain intact
- **AND** no further catalog page is requested after a failed authorization check

### Requirement: Gemini API reconnect requires a specific existing generation

Gemini enrollment SHALL create a server-generated account key or explicitly reconnect the same verified subject, project and stored grant generation. It MUST reject ambiguous identity hints, stale targets and implicit project changes. Manual HTTP imports MUST NOT claim or overwrite a reserved Gemini API key. Both paths SHALL serialize identity checks with writes. A successful reconnect MUST preserve manual pauses and apply the existing lifecycle rules.

#### Scenario: A reconnect races another update

- **WHEN** two attempts target the same stored grant or both create the same owner
- **THEN** only one can commit and the delayed result cannot replace the winning grant or inventory

#### Scenario: Manual records or other providers share identity hints

- **WHEN** a manual Gemini row already names the subject or the same normalized email
- **THEN** enrollment requires manual resolution and does not replace the row or create a duplicate
- **AND** the same hints on Antigravity do not affect Gemini enrollment

#### Scenario: Manual import conflicts with a verified Gemini account

- **WHEN** a generic Gemini import uses a reserved account key or an email already held by a reserved account
- **THEN** the dashboard API returns HTTP 409 with `gemini_identity_conflict` and leaves both identity and catalog intact

#### Scenario: A paused owner reconnects

- **WHEN** the owner renews the selected paused grant with a different email
- **THEN** the same account receives fresh credentials and inventory while it stays paused and ineligible for serving
