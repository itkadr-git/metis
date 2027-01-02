## MODIFIED Requirements

### Requirement: Managed Gemini Web sessions require a current client-bound identity grant

The worker SHALL obtain the verified identity and expiry from its configured session authority independently of the caller selecting a profile. It MUST bind the exact client and transport to one organization, profile, stable subject, normalized verified address and finite expiry. A profile selection MUST NOT supply or extend its own evidence.

#### Scenario: An authorized client is handed off

- **WHEN** a current grant identifies the selected imported profile, the exact prepared client and its transport
- **THEN** the worker SHALL accept the client for the issuer's lifetime and still require authorization for individual operations
- **AND** for that registry's lifetime the same subject MUST NOT move to another profile or be silently replaced on reconnect

#### Scenario: A grant cannot establish ownership

- **WHEN** evidence is absent, unverified, invalid, expired or names a different client, transport, organization, number or address
- **THEN** the handoff MUST fail before the registry takes ownership, starts a chat or discloses identity data

#### Scenario: Evidence is replaced or withdrawn

- **WHEN** an admission, delivery or cleanup check observes a missing or replaced grant
- **THEN** that generation MUST remain unusable even if the old evidence reappears, and the next cleanup sweep SHALL retire it
- **AND** the worker MUST withhold further successful output and require a new handoff for a renewed grant

#### Scenario: A failed turn loses its sign-in grant

- **WHEN** an operation authorization returns or raises, and again when a text or image turn releases its profile on any exit
- **THEN** the worker SHALL check the local grant before the next delivery or reuse and permanently invalidate that generation if confirmation is lost
- **AND** release SHALL preserve the turn's outcome, including cancellation, and allow cleanup to close the client once

#### Scenario: Only the operation is denied

- **WHEN** a turn is refused while the same sign-in grant remains valid
- **THEN** the profile SHALL remain usable for a later authorized turn without a new sign-in
