## ADDED Requirements

### Requirement: Account probes validate the terminal upstream result

For a streaming account probe that receives HTTP 200, the service SHALL consume the upstream SSE stream until a terminal response or end of stream. It SHALL report success only after `response.completed`. It SHALL report a non-success probe status for `response.failed`, `response.incomplete`, `error`, or a stream that ends without `response.completed`.

#### Scenario: Model rejection arrives after HTTP 200

- **WHEN** the upstream probe opens with HTTP 200 and then emits `response.failed` with error code `model_not_found`
- **THEN** the probe returns a non-2xx probe status
- **AND** the account is not treated as having completed the requested model call

#### Scenario: Probe completes normally

- **WHEN** the upstream probe emits `response.completed`
- **THEN** the probe returns the upstream HTTP 200 status

#### Scenario: Successful probe settles routing state

- **WHEN** a successful probe refreshes usage and settles advisory routing state
- **THEN** all account attributes required for settlement remain attached to the repository session
- **AND** settlement does not emit a detached ORM instance error
