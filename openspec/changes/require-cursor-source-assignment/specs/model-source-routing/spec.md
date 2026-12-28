## ADDED Requirements

### Requirement: Cursor client access requires an explicit source assignment

Client discovery and HTTP Responses SHALL require an API key explicitly scoped to the matching `cursor_subscription` source in addition to the existing model, account and transport policies. Missing credentials, disabled source scoping, an empty assignment or a different source SHALL NOT grant Cursor access. The dashboard picker SHALL remain available for configuring assignments. Ordinary compatible sources retain their existing scope rules.

#### Scenario: An existing key has no assigned sources

- **WHEN** a Cursor source starts serving an enabled model and a client has no matching source assignment, even if its model allowlist names the model
- **THEN** the client catalog omits the model, individual retrieval returns `404 model_not_found` and a valid request for that configured model on either HTTP Responses route receives `403 model_source_not_assigned` before provider selection or quota reservation
- **AND** the request cannot fall back to a Codex account

#### Scenario: An administrator grants then clears the assignment

- **WHEN** the administrator assigns the Cursor source to an eligible key and later clears the source list
- **THEN** that key can discover the model through `/v1/models` and use JSON or streaming Responses only while explicitly assigned
- **AND** the next request following revocation is denied even with a previously cached key

#### Scenario: A client requests direct WebSocket transport

- **WHEN** a client sends a reserved Cursor model over either Responses WebSocket endpoint
- **THEN** the gateway requires HTTP before choosing a Codex account, and the HTTP retry is subject to the same explicit assignment rule
