## ADDED Requirements

### Requirement: Serving requests target the Grok CLI chat proxy with the pinned Grok CLI identity

The serving client SHALL POST one Responses-API JSON payload to
`https://cli-chat-proxy.grok.com/v1/responses` carrying the OAuth bearer
token and the pinned public Grok CLI identity headers, and SHALL require an
access token. Streaming SHALL stay behind the shared egress policy: a
resolved upstream route, or the pooled session only with the direct-egress
opt-in.

#### Scenario: Requests carry the CLI identity and the stripped body

- **GIVEN** a Responses payload and an access token
- **WHEN** the upstream request is observed
- **THEN** it targets the chat-proxy responses URL with
  `X-XAI-Token-Auth: xai-grok-cli`, `x-grok-client-version`,
  `x-grok-client-identifier: grok-shell`, the matching `User-Agent`,
  `Accept: text/event-stream`, `Content-Type: application/json`, the bearer
  token, and a body without the unsupported fields

#### Scenario: Missing pieces fail before any network I/O

- **GIVEN** an empty access token, or no route and no direct-egress opt-in
- **WHEN** streaming is requested
- **THEN** it fails before contacting the network, with `invalid_request` for
  the missing token and the egress-guard error otherwise

### Requirement: Unsupported Responses fields are stripped at the provider boundary only

The fields `previous_response_id`, `stream_options`, `safety_identifier` and
`prompt_cache_retention` SHALL be removed from a copy of the payload before
the upstream POST, and the caller's payload SHALL NOT be mutated. Every other
field SHALL pass through unchanged.

#### Scenario: The strip touches only the outgoing body

- **GIVEN** a payload carrying the four unsupported fields plus `model`,
  `input` and `stream`
- **WHEN** the outgoing body is built
- **THEN** the four fields are absent from the body, the other fields keep
  their values, and the caller's payload still carries the four fields

### Requirement: Upstream events and usage are relayed as delivered

The client SHALL yield every upstream JSON SSE event in arrival order with its
`event:` type and parsed JSON payload, SHALL preserve usage inside the relayed
terminal event (extractable from both `response.usage` and a top-level
`usage`), and SHALL skip comment-only and non-object data blocks without
fabricating events. SSE framing SHALL survive CR/LF/CRLF endings and events
split across transport chunks.

#### Scenario: Events arrive in order and usage stays on the terminal event

- **GIVEN** a stream of `response.created`, `response.output_text.delta` and
  `response.completed` events whose completed event carries
  `response.usage`
- **WHEN** the stream is relayed
- **THEN** the events are yielded in order with their types, and the usage
  object is returned unchanged from the completed payload

#### Scenario: Keepalives and non-object blocks do not become events

- **GIVEN** a stream containing a comment keepalive, a `[DONE]` data block and
  a non-JSON data block between real events
- **WHEN** the stream is relayed
- **THEN** only the real JSON events are yielded

#### Scenario: Framing survives chunk splits and CRLF

- **GIVEN** one event's bytes split across several transport chunks, and a
  stream framed with CRLF line endings
- **WHEN** each stream is relayed
- **THEN** each stream yields exactly its one event, parsed intact

### Requirement: Streaming consumption is bounded

The client SHALL bound stream liveness and memory: an idle gap longer than the
idle timeout SHALL fail with the shared `StreamIdleTimeoutError`, an event
larger than the per-event byte bound SHALL fail with the shared
`StreamEventTooLargeError`, and total stream bytes beyond the stream cap SHALL
fail the same way. Bounds SHALL be caller-overridable around fixed defaults.

#### Scenario: An idle stream fails instead of hanging

- **GIVEN** an upstream that opens the SSE response and then sends nothing
- **WHEN** the idle gap exceeds the idle timeout
- **THEN** consumption fails with `StreamIdleTimeoutError`

#### Scenario: Oversized events and streams fail closed

- **GIVEN** a single event larger than the per-event bound, or a stream whose
  accumulated bytes exceed the stream cap
- **WHEN** the offending bytes are consumed
- **THEN** consumption fails with `StreamEventTooLargeError`

### Requirement: Pre-stream rejections are classified distinctly with fixed messages

Non-SSE or non-200 responses SHALL fail before any event is relayed, mapped
to one distinct classified code per upstream condition with a fixed
repository message. Upstream bodies SHALL never appear in messages, logs or
tracebacks, and pre-stream bodies SHALL be read only up to a fixed byte
bound.

#### Scenario: Credential, payment and version signals stay distinct

- **GIVEN** upstream responses with statuses 401, 403, 402 and 426
- **WHEN** each stream is opened
- **THEN** the errors carry `invalid_credentials`, `credential_forbidden`,
  `payment_required` and `client_version_outdated`, each with its fixed
  message and preserved status

#### Scenario: Unknown statuses reduce to the status code

- **GIVEN** a rejection with a status outside the classified set
- **WHEN** the stream is opened
- **THEN** it fails as `http_<status>` with the generic fixed message

#### Scenario: The two 429 shapes stay distinct

- **GIVEN** a 429 body carrying free-usage-exhausted markers and a 429 body
  without them
- **WHEN** each stream is opened
- **THEN** the first fails as `free_usage_exhausted` and the second as
  `rate_limited`

#### Scenario: Upstream error text is never echoed

- **GIVEN** error bodies that embed credential-like or version text
- **WHEN** the failures are raised and logged
- **THEN** the embedded text appears in neither the messages nor the logs

#### Scenario: A non-SSE 200 is rejected

- **GIVEN** a 200 response whose content type is not `text/event-stream`
- **WHEN** the stream is opened
- **THEN** it fails as `invalid_response` before any event is relayed

### Requirement: Truncated streams fail without inventing terminal events

A stream that ends before a terminal Responses event
(`response.completed`, `response.failed`, `response.incomplete` or `error`)
SHALL fail with `stream_truncated`, and a mid-stream transport failure SHALL
fail with the fixed `transport_error` message; neither SHALL emit any
synthesized terminal event, and a trailing partial block SHALL NOT be relayed
as an event.

#### Scenario: A dropped stream stays dropped

- **GIVEN** a stream that delivers `response.created` and one delta and then
  closes, or whose body read raises a transport error
- **WHEN** the stream ends
- **THEN** consumption fails with `stream_truncated` or `transport_error`,
  the events seen so far contain no terminal event, and no terminal event is
  appended

### Requirement: Egress ownership and cleanup follow the shared client policy

On the routed path the client SHALL use the shared route transport, SHALL
close a codex client it constructed itself and SHALL NOT close an injected
one, and SHALL release the upstream response when the stream ends, fails or is
abandoned early. On the direct path the shared session lease SHALL be released
and the response context SHALL exit in the same cases.

#### Scenario: Ownership and release survive success, failure and early break

- **GIVEN** an injected codex client, a constructed one, and a consumer that
  breaks after the first event
- **WHEN** each stream ends, fails on a rejected status, or is abandoned
- **THEN** constructed clients are closed and injected ones are not, and the
  upstream response is released in every case
