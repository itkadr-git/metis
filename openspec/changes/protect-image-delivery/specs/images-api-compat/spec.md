## ADDED Requirements

### Requirement: Image delivery is private and inline

Images JSON and SSE success responses MUST be private, prohibit HTTP storage and vary by authorization. Image results MUST use inline bytes without forwarding provider URL fields on the result or envelope. With API key authentication enabled, requests using a disabled, deleted or expired key MUST fail before dispatch. A proxy key alone MUST NOT grant access to the operator archive.

#### Scenario: Two keys use the same provider account

- **WHEN** two valid keys request images through the same account
- **THEN** each client receives its own bytes with `Cache-Control` containing `private` and `no-store` and `Vary` containing `Authorization`
- **AND** an upstream image or download URL is omitted while the actual file, usage and diagnostic identifiers are preserved

#### Scenario: Retrieval by ID or reuse of a remote image reference

- **WHEN** another key submits an image ID as a retrieval path or a remote URL as a Codex edit input
- **THEN** the request fails without returning a prior file, registering a new generation or charging the caller

#### Scenario: Revocation and expiry apply to subsequent image requests

- **WHEN** a previously authorized proxy key is disabled, deleted or expires
- **THEN** subsequent image requests with it return HTTP 401 before upstream dispatch
- **AND** an independently authorized key can still request an image

#### Scenario: The operator archive is enabled

- **WHEN** an archive record exists for a completed image operation
- **THEN** only dashboard principals with the required conversation permission can retrieve it, even when a proxy client knows the request ID
- **AND** the archive response prohibits HTTP storage and viewing that record does not trigger a new model call
