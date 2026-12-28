## ADDED Requirements

### Requirement: Browser approval runs under the initiating dashboard administrator

Browser login SHALL start only on an explicit protected dashboard request. Each start, poll and cancellation SHALL require a preset administrator with write access. Every flow SHALL be scoped to its initiator and session, opaque, bounded in number and time, and usable for at most one onboarding. A foreign or lost flow SHALL be indistinguishable from an unknown one.

#### Scenario: Approve with Cursor and import once

- **WHEN** an administrator starts a login and confirms with Cursor in a browser
- **THEN** the initiating session can poll and complete one verified personal-key onboarding with the same owner, usage and audit rules as the manual route
- **AND** repeated or simultaneous polls cannot repeat the exchange or persistence

#### Scenario: Reject cross-session actions

- **WHEN** another session attempts to poll or cancel using a valid flow ID
- **THEN** the request receives the unknown-flow response and the original session retains control

#### Scenario: Cancel, expire or stop before persistence

- **WHEN** a pending approval is cancelled, times out or the application shuts down
- **THEN** its helper is stopped, late results are discarded and no provider account or successful onboarding audit is created

### Requirement: Browser authorization isolates the vendor credential

Metis SHALL use the supported SDK login with browser confirmation, disabled credential persistence and private bounded communication. Only a validated Cursor HTTPS approval link and timing/flow metadata MAY be returned on start. The API SHALL NOT expose a vendor key, token or helper diagnostics. Responses SHALL disallow caching and application logs SHALL exclude links, credentials and provider error text.

#### Scenario: No supported helper is available

- **WHEN** an operator requests browser login without the runtime or SDK
- **THEN** an actionable fixed error is returned and manual key import remains available

#### Scenario: Malformed helper messages fail closed

- **WHEN** the helper returns an oversized message, an untrusted link or a malformed credential
- **THEN** the flow fails safely and no credential is imported or returned
