## Purpose

Make inline GIFs usable as still images on Codex subscription routes, with bounded local processing before the request can consume model capacity.

## Requirements

### Requirement: Codex accepts a bounded inline GIF as a static image

Codex Responses SHALL normalize an inline GIF in an `input_image` part to a PNG of its first frame, preserving transparency. The same bytes SHALL give the same result within a deployment. Conversion SHALL cover replayed history and nested tool results. The proxy MUST preserve other part fields, client cache keys, file-reference restrictions and non-GIF data.

#### Scenario: The caller selects a different provider

- **WHEN** an external model source owns the HTTP request
- **THEN** the Codex converter is skipped and the source adapter receives the original input

#### Scenario: An operator sends a GIF on a later turn

- **WHEN** a Codex HTTP or WebSocket turn includes a valid inline GIF
- **THEN** the model receives a decodable PNG containing the first frame and the client retains the requested response format
- **AND** a bridge-eligible image can reuse an existing bridge connection

#### Scenario: Replayed history includes other media

- **WHEN** GIF and PNG parts appear together in messages or tool outputs
- **THEN** the PNG is kept verbatim, only the GIF is converted and repeated GIF data is converted once per request

### Requirement: GIF decoding is bounded and fails locally

The proxy MUST bound encoded input, decoded bytes, pixels, output bytes and aggregate conversion work. GIF rendering SHALL run off the event loop. An invalid or oversized GIF MUST fail before model dispatch with status 400, an `invalid_request_error` envelope and a safe error code. Failures MUST NOT expose image data or raw decoder diagnostics.

#### Scenario: Invalid frame or oversized image

- **WHEN** a request contains an unreadable GIF, an oversized input, or a frame outside local limits
- **THEN** the proxy returns `invalid_image` or `payload_too_large` without contacting the model provider or charging the request
- **AND** a subsequent valid request can proceed
