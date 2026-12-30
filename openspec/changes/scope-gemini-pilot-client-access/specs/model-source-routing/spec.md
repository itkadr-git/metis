# Spec Delta

## ADDED Requirements

### Requirement: Gemini pilot catalog access is a separate one-model decision

Only the authorized HTTPS pilot administrator with key read and assignment permissions SHALL be able to preview, explicitly confirm and revoke temporary visibility of one prepared public model for one existing key. Confirmation MUST bind the same session, owner grant, project, model and key generation. Access MUST expire within fifteen minutes and on worker shutdown. No action SHALL change ordinary assignments, limits or model restrictions, authorize spending or enable generation.

#### Scenario: An operator grants visibility

- **WHEN** the administrator confirms the current single-use preview within five minutes
- **THEN** only that key can discover the selected model, and the grant is audited
- **AND** a conflicting grant, stale reference, second session or repeated confirmation cannot replace the decision

#### Scenario: An operator withdraws access

- **WHEN** the administrator revokes the key's pilot access
- **THEN** its pending and active decision is withdrawn, an effective revocation is audited and an in-flight lookup cannot restore access
- **AND** the key's ordinary assignments and access to other sources are preserved

### Requirement: Private Gemini discovery rechecks current authority

The private pilot model list SHALL require a valid bearer key on the configured HTTPS origin even when general proxy authentication is optional. It SHALL return only a currently permitted public name for that exact key, subject, project and mapping, or an empty list. It MUST recheck the administrator, permit, account, model evidence, key restrictions and applicable pricing on reads. The ordinary assembly MUST omit the routes. Responses MUST exclude private metadata.

#### Scenario: A client reads after a policy change

- **WHEN** a key is rotated, its policy excludes the model or source, the owner loses access, the mapping changes or the pilot permission expires
- **THEN** discovery cannot disclose the old model even with a warm authentication cache
- **AND** a different client, another project or a dashboard cookie alone cannot obtain that visibility

#### Scenario: Revocation does not replace bearer authentication

- **GIVEN** a client has warmed the authentication cache and its temporary grant is revoked
- **WHEN** its key is deactivated before the next private catalog read
- **THEN** the response is an authentication error rather than a successful empty list

#### Scenario: A catalog read preserves expired limit counters

- **GIVEN** a valid key has an expired limit window and no active grant
- **WHEN** it reads the private catalog
- **THEN** the response contains an empty list
- **AND** the stored counter and reset deadline remain unchanged

#### Scenario: Saved model authority changes during review

- **WHEN** the source is disabled or its mapping or confirmed inventory changes while preview, confirmation or discovery awaits stored evidence
- **THEN** the operation fails closed or returns an empty list without releasing the stale model

#### Scenario: A client inspects the catalog

- **WHEN** an authorized client reads the private list
- **THEN** the browser receives a private non-cacheable response without a provider request or usage reservation
- **AND** the normal client catalog does not gain a Gemini entry
