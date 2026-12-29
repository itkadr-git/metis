# Spec Delta

## ADDED Requirements

### Requirement: Gemini pilot source preparation requires a separate confirmation

Only the initiating HTTPS administrator in an explicit pilot SHALL be able to preview the latest successful enrollment for five minutes and separately confirm its selected `gemini/<slug>` mapping. Preview MUST expose only the project label, declared API billing mode, public name and a single-use reference. Neither action SHALL call Google, assign a key, authorize spending or enable public routes. The ordinary server MUST omit both actions.

#### Scenario: An administrator chooses one of several observed models

- **WHEN** the administrator previews the completed attempt and explicitly confirms its current reference
- **THEN** only the selected streaming text mapping is added to the verified project and one setup success is audited
- **AND** enrollment and preview alone create no source, and the result exposes no private identifier or provider diagnostics

#### Scenario: A reference is changed, stale or used twice

- **WHEN** a caller supplies a different session, substitutes a model or project, omits explicit consent, repeats a confirmation or uses an expired offer
- **THEN** the request fails without a new setup or success audit
- **AND** a later sign-in on the same session supersedes the earlier offer

### Requirement: Gemini pilot setup preserves existing client access

Pilot setup MUST require the same verified grant, current inventory, project policy and administrator at commit. Adding a mapping to a source already assigned to any client key SHALL fail atomically. An identical enabled mapping MAY be reused without modification. Disabled or conflicting mappings MUST remain intact and MUST NOT be reported as prepared.

#### Scenario: An existing source has a client

- **WHEN** the pilot would add a model to a source already assigned to a key, even one with model restrictions
- **THEN** preparation refuses the addition and the client retains its existing mappings and assignments
- **AND** a different project's assignments do not block preparation

#### Scenario: Authority changes or a mapping is disabled

- **WHEN** the owner grant, project, model confirmation or operator changes before setup finishes, or the selected entry is disabled
- **THEN** the pilot returns a fixed failure without changing the saved account, source settings or client access

### Requirement: Gemini project approval survives storage waits

Gemini project setup SHALL recheck project approval after staging writes and before commit. Discovery, selection and resolution SHALL recheck approval after reading stored access and before returning a positive result. Missing, mismatched or unavailable authority MUST fail closed without selecting a substitute.

#### Scenario: Approval changes during storage access

- **WHEN** approval is withdrawn, points to a different project or becomes unreadable during setup or lookup
- **THEN** staged writes roll back and lookups cannot release stale access, even if a second project uses the same alias
