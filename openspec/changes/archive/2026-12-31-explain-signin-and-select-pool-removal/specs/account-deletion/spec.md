## ADDED Requirements

### Requirement: Operators review selected pool accounts before removal

Writers SHALL be able to select visible IDs individually or by filter and clear selection. Selection SHALL start empty. Review SHALL list exact targets and count, respect privacy mode and explain chat history retention. Only confirmed, still eligible IDs SHALL use audited pool deletion with history retention, once per submission. Results SHALL distinguish confirmed removals from unresolved targets and refresh the lists.

#### Scenario: An operator narrows a large list

- **WHEN** an operator selects filtered accounts, changes the filter or ordering and reviews the selection
- **THEN** only explicitly selected visible accounts appear, regardless of sorting
- **AND** cancellation sends no deletion request

#### Scenario: One request fails

- **WHEN** the server confirms one removal but another fails or loses its response
- **THEN** the successful account leaves the selection and the operator can identify the unresolved account without an automatic retry
- **AND** no connector record or provider account is deleted by the batch

### Requirement: Pool removal can require the reviewed status

The existing account DELETE SHALL accept an optional `expected_status` matching a pool account status. The server SHALL check the condition at the deletion write. A mismatch on an existing unmarked account SHALL yield a conflict without marking, wiping or invalidating the account. Requests without the condition SHALL retain their current behavior.

#### Scenario: Displayed quota status differs from the stored status

- **WHEN** a writer lists an account whose effective quota status differs from its stored status
- **THEN** the list supplies `storedStatus` for the deletion precondition and keeps the effective status for display and filtering

#### Scenario: Reauthentication completes during review

- **WHEN** a caller requests removal with `expected_status=reauth_required` after the account has returned to active
- **THEN** the server responds with 409 and the account remains available with its credentials and assignments intact
