## ADDED Requirements

### Requirement: Grok structured terminal failures preserve their class

Grok HTTP Responses SHALL classify recognized rate, quota, credential and server failures on `response.failed` or `error` before redaction. JSON, SSE and the request log SHALL share a fixed safe code. The log SHALL retain actual upstream HTTP status and observed usage. Unknown failures, policy refusals and local tool refusals MUST NOT penalize an account. Free text MUST NOT determine the health outcome.

#### Scenario: An error arrives after a partial answer

- **WHEN** Grok sends a recognized failure after starting an HTTP 200 event stream
- **THEN** JSON returns the mapped error or SSE emits one failure terminal with a safe code
- **AND** the request log records one error with upstream status 200 and no raw provider diagnostics
- **AND** the gateway does not repeat the request or invoke a tool

#### Scenario: No reliable health evidence

- **WHEN** an unknown or local refusal contains text mentioning an expired token, quota or server error
- **THEN** the gateway returns the generic safe failure and releases the account without changing its health

### Requirement: Grok failure settlement preserves account and key ownership

A public Grok dispatch SHALL handle the key reservation before applying a failure cooldown or conditional reauthorization. The selected account SHALL remain claimed until the health outcome is applied once. A classified terminal already observed MUST survive the consumer closing at that event. A disconnect before a failure is observed MUST NOT penalize the account.

#### Scenario: Rejection at the open or in a terminal

- **WHEN** a provider rate limit, quota failure, server failure or credential rejection is observed
- **THEN** the reservation is released once before health changes and both the account claim and source admission are returned
- **AND** an old credential rejection cannot change a newly authorized or manually paused account

#### Scenario: Key release encounters a persistence failure

- **WHEN** a Grok failure requires a health update and the first attempt to release the key reservation fails
- **THEN** the gateway waits for one idempotent fallback release and applies the health update only after confirmation
- **AND** if both writes fail it returns the account claim neutrally and leaves the reservation to tracked cleanup
- **AND** failures during these steps do not replay inference or replace the original public failure
