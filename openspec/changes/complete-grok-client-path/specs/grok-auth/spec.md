## MODIFIED Requirements

### Requirement: Accounts UI drives the Grok device flow safely

The provider accounts section SHALL offer Grok device authorization beside manual onboarding. While pending it SHALL show only the verification URL, user code and expiry, follow server poll intervals including `slow_down`, refresh accounts on success, and support a fresh start after a terminal outcome. Closing or unmounting SHALL cancel timers and invalidate late responses. Neither the flow id nor credentials SHALL be rendered or logged.

#### Scenario: Pending, slow down and success

- **WHEN** the provider answers pending, then slow_down, then success
- **THEN** the UI follows the updated intervals, refreshes the account list and continues to setup when the success includes a saved Grok account and setup information
- **AND** older responses without these facts retain the close-on-success behavior

#### Scenario: Late response after unmount

- **WHEN** a poll resolves after its owning section unmounted
- **THEN** it produces no success callback, toast or state update

#### Scenario: Terminal denial can restart

- **WHEN** authorization is denied
- **THEN** the UI shows the safe error and can start a new flow without reusing the old flow id

## ADDED Requirements

### Requirement: Operators can review client access from a Grok account

Newly authorized and saved Grok accounts SHALL share a setup view based on current account facts. Only permitted operators SHALL access the key picker. It SHALL distinguish disabled, expired, model-restricted, already assigned and assignable keys. A proposed source addition MUST retain existing assignments, show effective models and require confirmation. The view MUST NOT change key policy on open, selection or cancellation.

#### Scenario: Review an existing key

- **WHEN** an operator selects a key with existing assignments and an exact model allowlist
- **THEN** the operator sees the permitted intersection and a draft adding the Grok source to the previous set
- **AND** only a confirmed edit writes the new set using the reviewed source policy

#### Scenario: Access review after reload

- **WHEN** an operator reopens the account after saving
- **THEN** the current key assignment and model eligibility are read again without repeating sign-in

#### Scenario: Ineligible access

- **WHEN** source discovery is incomplete or an account is inactive
- **THEN** the UI shows the current state without offering an assignment
- **AND** a read-only viewer cannot initiate a mutation

#### Scenario: An account becomes unavailable during review

- **WHEN** a refresh immediately before confirmation cannot verify the same active account, source and public models
- **THEN** the panel discards the proposal, reports the change and does not submit a key update
