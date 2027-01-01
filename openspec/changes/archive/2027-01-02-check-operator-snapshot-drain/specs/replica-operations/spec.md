## ADDED Requirements

### Requirement: Operators can check outstanding work before a recovery snapshot

`GET /internal/drain/snapshot-check` SHALL require both a loopback socket peer and a loopback resolved client. It SHALL return HTTP 200 with status `clear` only when the same unexpired reversible drain has quiet request, bridge and persistence observations around a successful read showing zero `reserved` and `settling` API-key reservations. The check MUST be read-only and separate from lightweight drain status and preStop.

#### Scenario: An open reservation outlives local work

- **WHEN** an authorized operator checks a quiet process with outstanding reservations in the configured database
- **THEN** the check returns HTTP 409 with status `blocked` and separate aggregate counts for both outstanding states
- **AND** after settlement or release an idle bridge connection alone does not prevent a clear sample

#### Scenario: The process is busy or the drain changes

- **WHEN** admission is open, shutdown is committed, the drain has expired or changed, or active requests, blocking bridge work or registered persistence are observed
- **THEN** the check returns HTTP 409 and a fixed reason
- **AND** it neither starts nor stops the drain and leaves ongoing work alone

#### Scenario: Bridge markers and a late shutdown

- **WHEN** a completed bridge creation marker is still registered
- **THEN** the check reports bridge work and leaves the marker for normal cleanup
- **AND** if shutdown commits or the drain expires during the final local observation the check cannot report `clear`

#### Scenario: The observation is unavailable

- **WHEN** local observations are missing or invalid, or the database read fails or exceeds its budget
- **THEN** the check returns HTTP 503 with status `unknown` and no invented zero counts
- **AND** the response omits identifiers, raw errors and request data and cannot be cached

#### Scenario: The caller is outside the operator boundary

- **WHEN** the socket peer or resolved client is missing or remote
- **THEN** the check returns HTTP 403 before reading activity or the database
- **AND** the route remains absent from the public API schema
