# Copilot session v1 Specification

## Purpose

Define owner-scoped SDK sessions, their second turns, explicit tools and cancellation.

## Requirements

### Requirement: Copilot sessions are durably owned

A Copilot session SHALL bind its public UUID to one provider account and one dashboard owner, model and lifecycle. Every create, resume, model-list, turn and cancel operation SHALL recheck the owner, account lifecycle and access-token expiry. Another dashboard user or a cancelled session MUST be refused before any SDK or runtime call.

#### Scenario: Second turn resumes only the owner session

- **GIVEN** user A created a Copilot session
- **WHEN** A sends a second turn and user B attempts the same session
- **THEN** A's session is resumed and B is refused without a runtime call

#### Scenario: Expired access cannot resume

- **GIVEN** a session whose account access token expired or whose owner changed
- **WHEN** a new turn is requested
- **THEN** it is refused before token decryption or runtime work

### Requirement: SDK sessions use explicit authentication and tools

The adapter SHALL use `mode: empty`, per-session GitHub token providers and only explicitly registered tools. It MUST NOT use ambient CLI authentication, a shared service token, BYOK, ambient filesystem tools or skills. Token plaintext SHALL NOT enter logs, API responses or audit details.

#### Scenario: Custom marker tool is approved and observable

- **GIVEN** a session with the custom `echo_marker` tool
- **WHEN** the agent requests the marker with a unique value
- **THEN** only that tool receives an approval decision and its exact result is returned

### Requirement: Copilot session cancellation is terminal and single-owner

Cancellation SHALL abort the current turn, delete the SDK session and mark the durable session cancelled. Repeated cancellation SHALL be idempotent and MUST NOT recreate or resume the session. A different user SHALL receive safe not-found.

#### Scenario: Owner cancels a session

- **WHEN** the owner cancels the session
- **THEN** abort and delete happen once, the durable state is cancelled and a later turn is refused before runtime work

### Requirement: Model and turn results stay user-scoped

Model catalogs and turn results SHALL use the authenticated account's token and return only public model IDs, public content and non-secret lifecycle facts. No other user's catalog, session, token or usage metadata is exposed.

#### Scenario: Two users receive independent catalogs

- **GIVEN** users A and B have different Copilot entitlements
- **WHEN** each lists models
- **THEN** each response uses that user's token and contains only that user's public model IDs
