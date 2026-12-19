## ADDED Requirements

### Requirement: Explicit account credential refresh

`POST /api/accounts/{account_id}/refresh` SHALL require a valid admin dashboard session with write access and SHALL invoke the existing OAuth refresh mechanism with `force=True` for the selected account. The response SHALL contain only the account id, a success status, and non-secret refresh timestamp metadata. It SHALL NOT contain access tokens, refresh tokens, id tokens, encrypted credentials, or authorization cookies.

#### Scenario: Operator forces rotation

- **WHEN** an authorized administrator refreshes an existing account
- **THEN** the service invokes `AuthManager.ensure_fresh` with `force=True`
- **AND** the persisted account reflects the refreshed credential metadata
- **AND** the response contains no credential material

#### Scenario: Refresh fails

- **WHEN** the upstream refresh fails
- **THEN** the service returns the established dashboard conflict envelope
- **AND** it does not report a successful rotation

#### Scenario: Account does not exist

- **WHEN** the requested account id does not exist
- **THEN** the service returns the established dashboard not-found response

#### Scenario: Caller lacks access

- **WHEN** a caller has no valid admin session or lacks write access
- **THEN** the existing authentication or permission response is returned
- **AND** no OAuth refresh is attempted
