## RENAMED Requirements

- FROM: `### Requirement: Grok subscription sources serve streaming Responses only`
- TO: `### Requirement: Grok subscription sources serve JSON and streaming Responses`

## MODIFIED Requirements

### Requirement: Grok subscription sources serve JSON and streaming Responses

Both HTTP Responses routes SHALL match `grok/<slug>` only to an enabled `grok_subscription` source with the exact ID, streaming support and key permission. Managed sources MUST require explicit assignment and current account support. Both formats SHALL use one Grok stream and the public model in responses, policy, usage and logs. Other shapes retain their gates and discovery uses the separate Grok projection.

#### Scenario: An enabled assigned Grok source serves a streaming request

- **GIVEN** an enabled `grok_subscription` source declaring streaming Responses support for `grok/grok-code-fast-1`, and a key assigned to it
- **WHEN** the client posts `stream: true` to either Responses route
- **THEN** the client receives SSE and the upstream model ID is substituted only on the provider wire

#### Scenario: Explicit JSON and transport defaults

- **WHEN** an authorized client requests `stream: false` on either route or omits `stream` on `/v1/responses`
- **THEN** it receives one JSON response, never generic forwarding or a second call
- **AND** omitting `stream` on `/backend-api/codex/responses` selects SSE

#### Scenario: A disabled Grok source is refused without a subscription fallback

- **GIVEN** a disabled Grok source or model
- **WHEN** a client requests its `grok/<slug>` model
- **THEN** the proxy answers `503 model_source_disabled` naming the Grok subscription model source and never dispatches the request to a ChatGPT account

#### Scenario: Streaming support is mandatory on the upstream

- **WHEN** an assigned Grok model lacks streaming support and a client requests JSON or SSE
- **THEN** the proxy returns `503 model_source_streaming_disabled` before reserving usage or acquiring an account

#### Scenario: Non-Responses shapes stay gated to OpenAI-compatible sources

- **GIVEN** an enabled `grok_subscription` source
- **WHEN** a chat completions, audio transcription, embeddings, decisions, or system one request names one of its `grok/<slug>` models
- **THEN** no Grok source is selected for that request

#### Scenario: A different source cannot claim a Grok name

- **GIVEN** another source also declares the same `grok/<slug>` ID
- **WHEN** a key assigned only to that other source requests Responses
- **THEN** it cannot discover or dispatch the Grok model through that source

### Requirement: Unsupported Grok shapes are refused before account selection

A reserved `grok/` candidate MUST never reach a ChatGPT account. For either response format the proxy SHALL refuse a `previous_response_id`, an uploaded file reference, a terminal compaction trigger or an opaque turn-state token before any account selection.

#### Scenario: A non-streaming request is refused

- **GIVEN** a JSON request with a previous response ID
- **WHEN** the client posts it with `stream: false`
- **THEN** the gateway rejects the continuity reference with `400 model_source_continuity_unsupported`, without reserving usage or selecting an account

#### Scenario: Continuity-bearing shapes are refused

- **GIVEN** a Grok-owned request carrying a `previous_response_id`, an `input_file` reference, or an opaque turn-state token
- **WHEN** the client posts it
- **THEN** the proxy answers `400 model_source_continuity_unsupported`

#### Scenario: A compaction trigger is refused

- **GIVEN** a Grok-owned request whose input ends with a compaction trigger
- **WHEN** the client posts it
- **THEN** the proxy answers `400 compaction_unsupported`

## ADDED Requirements

### Requirement: Grok JSON completion requires a usable terminal response

JSON SHALL preserve the completed or incomplete SSE terminal's ID, status, output including function calls, and reported usage. The gateway MUST bound output reconstruction and MUST NOT accept a failure, pending acknowledgement, malformed response or truncated stream as a successful answer. One dispatch SHALL own the relay, lease, reservation and request row through cancellation or completion.

#### Scenario: Equivalent completed and incomplete answers

- **WHEN** the same events are served as SSE and JSON, including indexed items with empty terminal output
- **THEN** both formats expose the same final output in index order and identical public model, status and usage
- **AND** each request uses one upstream call and one successful settlement for the reported usage

#### Scenario: The stream ends without an answer

- **WHEN** an opened stream ends without a terminal, reports `response.failed` or `error`, or supplies an unusable success envelope
- **THEN** JSON returns a fixed 502 error with `model_source_stream_truncated`, `model_source_response_failed` or `model_source_response_invalid` respectively, without provider error text
- **AND** the attempt writes one error row, releases its reservation and never retries

#### Scenario: Invalid output cannot consume a key reservation

- **WHEN** a terminal contains unencodable JSON, incompatible status, an invalid output type or excessive reconstructed items
- **THEN** the gateway rejects the answer before charging the key
- **AND** an application failure retains reported token counts and timings in the request row without exposing provider diagnostics to clients

#### Scenario: Usage missing or client disconnected

- **WHEN** a limited key's JSON response lacks usable usage
- **THEN** the gateway returns `502 usage_unavailable` and releases the reservation
- **AND** a disconnect while waiting for an answer with no reported usage releases the reservation and lease without a charge or account demotion
