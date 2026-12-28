## ADDED Requirements

### Requirement: Cursor enrollment supplies conservative managed mappings

On first verified enrollment without an existing Cursor source or prior binding, the service SHALL create a Responses-only managed source without a source key. It SHALL add missing `cursor/<id>` mappings to its enabled managed source, respecting operator aliases, conflicts, disabled entries and pricing. Enrollment SHALL NOT grant client permissions, adopt manual sources or recreate a deleted managed source.

#### Scenario: An operator owns the configuration

- **WHEN** an operator renames or disables a mapping, disables the source, or deletes the managed source before reconnecting
- **THEN** enrollment preserves that choice and access remains subject to enabled mappings and explicit assignment

### Requirement: Cursor clients and dispatch use observed upstream IDs

Cursor client listing, retrieval and HTTP execution SHALL require an enabled mapping whose exact upstream ID was observed on an eligible account's current grant. Dispatch SHALL verify the selected grant and model again before contacting Cursor. Account restrictions and owner pins SHALL narrow the candidates. Operator configuration SHALL remain accessible independently of eligibility.

#### Scenario: Owners have disjoint inventories

- **WHEN** two owners each report a different model and a client requests one on either HTTP Responses route
- **THEN** only an eligible owner of that model can serve it and request attribution uses an opaque reference

#### Scenario: The final eligible owner is lost

- **WHEN** the last matching grant is paused, expired, deleted or replaced with one lacking that model
- **THEN** new client discovery omits it and execution cannot start a run with that owner or fall back to another provider
