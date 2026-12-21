## ADDED Requirements

### Requirement: Cursor Agent text streaming transport

Metis SHALL provide a Cursor Agent v1 transport that encodes one text Run with pinned protobuf fields, sends it through native HTTP/2 Connect egress and decodes text deltas, terminal events and available usage. Access tokens and derived cookie values SHALL NOT appear in logs or error payloads.

#### Scenario: Text response completes

- **GIVEN** a valid Cursor access token and a native HTTP/2 egress helper
- **WHEN** a text Run is streamed
- **THEN** text deltas are emitted in order, the terminal event carries available usage, and the response is closed

#### Scenario: Unsupported interaction fails closed

- **WHEN** the upstream sends an exec, key-value, exec-control or interaction-query message requiring a client reply
- **THEN** the transport raises a typed `unsupported_exec` failure and closes the response instead of stalling or silently ignoring the obligation

#### Scenario: Native helper is unavailable

- **WHEN** no native egress helper is installed
- **THEN** the transport raises a typed capability error before dispatch and never degrades to an HTTP/1.1 request

### Requirement: Cursor transport bounds and cleanup

The transport SHALL bound frame size, total response bytes, response-head wait and frame idle gaps. It SHALL close the upstream response on completion, failure, early consumer exit and cancellation. Unsupported client-reply obligations SHALL produce a typed failure instead of stalling.

#### Scenario: Early consumer exit releases the response

- **WHEN** the consumer stops reading or cancels the Cursor stream
- **THEN** the native response is closed and no upstream error is fabricated for the client departure
