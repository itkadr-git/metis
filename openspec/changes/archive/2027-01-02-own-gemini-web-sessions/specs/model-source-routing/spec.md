## ADDED Requirements

### Requirement: Managed Gemini Web turns share one profile owner

A worker's Gemini Web session registry SHALL accept a dedicated prepared client only for a matching imported profile and a finite grant. It MUST reserve the profile exclusively across text and image delivery until the entire turn releases its streams, and verify current access to the requested operation. The local inventory alone MUST NOT authorize service.

#### Scenario: Another turn arrives while a profile is in use

- **WHEN** a managed text or image turn holds a profile
- **THEN** a concurrent turn on that profile SHALL fail as busy before starting another chat
- **AND** other profiles SHALL remain independent and confirmed text history SHALL be isolated by the full caller scope

#### Scenario: An identity, permission or transport changes

- **WHEN** the local organization or address no longer matches at admission, or a delivery check encounters a stale generation, changed transport, expired grant or revoked access
- **THEN** the registry MUST refuse further use under that authorization without replaying the turn, publishing a new success or disclosing private identifiers

#### Scenario: A client retires

- **WHEN** a generation is retired, an expired session is swept or the registry shuts down
- **THEN** new work on the affected binding MUST stop immediately and the owned client SHALL close once after any active turn releases its streams
- **AND** competing cleanup calls SHALL share the close result, including a bounded close failure, and a delayed retirement of an old generation MUST NOT close its replacement
