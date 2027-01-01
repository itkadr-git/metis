## ADDED Requirements

### Requirement: Gemini pilot renewal targets one expired enrollment

An explicitly configured HTTPS pilot SHALL allow its designated administrator to renew a selected Gemini enrollment only with a current permit explicitly allowing reconnect, a verified matching subject, the same project, a permitted model and fresh user consent. The action MUST be limited to a reauthentication-required row or an active row with expired or missing expiry. An ordinary installation or a permit omitting renewal MUST NOT offer the action.

#### Scenario: An operator renews an expired grant

- **WHEN** the administrator requests renewal from an eligible row, selects the approved project and model, consents and completes Google authorization for the same owner
- **THEN** the pilot updates that row and its confirmed inventory atomically, retaining its local key and history reference
- **AND** the dashboard reports renewal and refreshes the list without creating a source, enabling generation or assigning a client key

#### Scenario: The target is unavailable or changes

- **WHEN** the selected account, grant generation, project, verified subject, eligible state, session or permit changes before authorization or commit
- **THEN** the pilot refuses the stale attempt without replacing the grant, clearing a pause or creating a duplicate
- **AND** a failure or lost result cannot start another sign-in automatically

#### Scenario: The operator starts a different operation

- **WHEN** a caller swaps a renewal selection with a new enrollment selection, changes session, omits consent or reuses a consumed selection
- **THEN** the pilot refuses the handoff and does not infer a target by matching an email
- **AND** the interface keeps the administrator's selection separate from private owner identifiers and credentials
