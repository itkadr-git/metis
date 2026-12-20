## ADDED Requirements

### Requirement: The adapter opens a Grok Responses stream eagerly before any HTTP 200

The adapter SHALL pull the first relayed event and build its canonical frame
before returning the stream. Every pre-stream failure -- the egress guard, a
transport loss, an HTTP rejection, a non-SSE 200, a stream closed before its
first event, an overall-deadline expiry, and a first-event protocol failure
-- SHALL surface from the open as a `ModelSourceForwardingError` carrying a
fixed error envelope.

#### Scenario: The first event is already relayed when the open returns

- **GIVEN** a relay that yields `response.created` first
- **WHEN** the adapter opens the stream
- **THEN** the relay has recorded exactly one pull, the returned stream's
  `upstream_status_code` is `200`, `usage_holder.first_frame_at` is set, and
  the body's first chunk frames that event

#### Scenario: A stream that closes before its first event fails the open

- **GIVEN** an SSE 200 whose relay reports a truncation before any event
- **WHEN** the adapter opens the stream
- **THEN** it raises `502 invalid_upstream_response` with
  `upstream_status_code` `200`, and the relay is released

### Requirement: Pre-stream Grok failures map to credential-safe forwarding errors

Every mapped error SHALL carry a fixed, credential-safe message with no echo
of upstream bodies, secrets or exception text. Grok credential rejections
SHALL be recoded to `502` (never `401`/`403`, which an API-key client would
read as its own key being rejected); quota exhaustion and rate limits SHALL
surface as `429`; the upstream HTTP status SHALL be preserved only on
`upstream_status_code`. A first-event silence SHALL be a `504
model_source_timeout` with the `first_frame` phase.

#### Scenario: Credential rejection is recoded, not passed through

- **GIVEN** the relay rejects the request with HTTP 401
- **WHEN** the adapter opens the stream
- **THEN** the client-facing status is `502` with code
  `model_source_credentials_error`, `upstream_status_code` is `401`, and the
  planted secret in the upstream message does not appear in the payload

#### Scenario: Rate limit stays a 429 with the upstream status preserved

- **GIVEN** the relay reports `rate_limited` with HTTP 429
- **WHEN** the adapter opens the stream
- **THEN** the client-facing status is `429` with the fixed rate-limit
  message and `upstream_status_code` `429`

### Requirement: Relayed bytes are canonical single-event SSE frames with an agreeing type

Every body chunk SHALL be exactly one complete `format_sse_event` frame. The
SSE `event:` header and the JSON `type` SHALL agree: a missing type is filled
from a valid header, a contradiction is a protocol failure, and a non-string
`type` is relayed untouched.

#### Scenario: Frames are complete and canonical

- **GIVEN** a relay of typed events
- **WHEN** the body is consumed
- **THEN** each chunk is one blank-line-terminated frame with one `event:`
  line and one `data:` line, byte-identical to the `format_sse_event` framing
  of the same payload

#### Scenario: A missing JSON type is filled from the header

- **GIVEN** a relayed event whose `event:` header is `response.created` and
  whose JSON has no `type`
- **WHEN** the frame is relayed
- **THEN** the chunk starts with `event: response.created` and its JSON
  carries `"type": "response.created"`

#### Scenario: A header/type contradiction fails closed

- **GIVEN** a relayed event whose `event:` header is `response.created` and
  whose JSON `type` is `response.completed`
- **WHEN** the adapter builds the frame
- **THEN** it raises `502 invalid_upstream_response` with the fixed
  protocol-failure message, quoting neither value -- at the open when the
  first event conflicts, mid-stream otherwise

### Requirement: The dispatch usage holder is maintained through the existing parser

The adapter SHALL feed every relayed frame through
`SourceStreamUsageParser(response_shape="responses")` so the holder records
the response id, the `response.created` envelope, the terminal kind, delta
characters, first output item, first content and usage exactly as the
dispatch owner reads them, and SHALL stamp `first_frame_at` when the open
returns with the first event in hand.

#### Scenario: A completed stream records the observations

- **GIVEN** a relay of `response.created`, `response.output_item.added`, a
  `response.output_text.delta` of three characters and `response.completed`
  carrying `response.usage`
- **WHEN** the body is fully consumed
- **THEN** the holder carries the response id and created envelope, marks the
  output item and content seen, counts three delta characters, holds the
  usage, and its terminal kind is `completed`

### Requirement: The adapted stream is bounded by an overall deadline

The adapter SHALL bound the whole stream -- the open and every relayed event
-- with `total_deadline_seconds` (default
`GROK_SOURCE_TOTAL_DEADLINE_SECONDS = 600`), enforced through the scheduler
and clock seams. Expiry SHALL be a `504 model_source_timeout` with the
`total` phase and SHALL release the relay. The public path SHALL NOT run
without an overall bound.

#### Scenario: A stalling relay expires mid-stream

- **GIVEN** a relay that stops producing after the first event and a 60 s
  overall deadline on the virtual scheduler
- **WHEN** the clock advances past the deadline
- **THEN** the body raises `504 model_source_timeout` with phase `total` and
  the relay is released

#### Scenario: A stalling relay expires during the open

- **GIVEN** a relay whose first pull never completes
- **WHEN** the clock advances past the overall deadline
- **THEN** the open raises `504 model_source_timeout` with phase `total` and
  the relay is released

### Requirement: A truncation after the relay started ends the body without a terminal

When the relay reports `stream_truncated` after at least one frame was
relayed, the adapter SHALL end the body cleanly -- without a terminal frame
and without raising -- so the existing public wrapper synthesizes the
client-visible failure event and `SourceDispatch` settles the attempt as a
released error. The adapter SHALL NOT invent a `response.completed`,
`response.incomplete` or `response.failed` event.

#### Scenario: A truncated relay ends as a clean, terminal-less stream

- **GIVEN** a relay of `response.created`, a delta, and then a
  `stream_truncated` failure
- **WHEN** the body is consumed
- **THEN** exactly the two frames arrive and iteration ends normally, the
  holder's terminal kind stays unset, and the relay is released

### Requirement: Cancellation is never an upstream failure

A client departure surfacing as `asyncio.CancelledError` or `GeneratorExit`
SHALL propagate unchanged -- the adapter SHALL NOT map it to a
`ModelSourceForwardingError` -- and the relay SHALL still be released through
the transport latch.

#### Scenario: A cancelled body still releases the relay

- **GIVEN** a body blocked on a relay that stopped producing
- **WHEN** the consuming task is cancelled
- **THEN** the cancellation propagates unchanged and the relay generator is
  finalized

### Requirement: Closes are idempotent and cover a never-started body

The stream's `aclose()` SHALL release the relay exactly once, SHALL be safe
to call repeatedly and concurrently with the body's own close path, and SHALL
release the relay even when the body was never iterated.

#### Scenario: A body that never starts still releases the relay

- **GIVEN** an opened stream whose body was never iterated
- **WHEN** the stream is closed
- **THEN** the relay generator is finalized, and a second close changes
  nothing and pulls nothing

#### Scenario: An early close stops the relay

- **GIVEN** one frame consumed from the body
- **WHEN** the stream is closed
- **THEN** the relay is finalized and no further events are pulled

## ADDED Requirements

### Requirement: Operators create a grok_subscription source against the fixed public endpoint

The model-source create contract SHALL accept `kind: "grok_subscription"`. A
Grok subscription source MUST use the fixed public endpoint
`https://cli-chat-proxy.grok.com/v1` and MUST NOT require or store a source
API key -- Grok credentials live in provider accounts. A create payload that
names another endpoint or carries an API key MUST be rejected with a
model-source validation error. The default `openai_compatible` behavior MUST
remain unchanged for payloads that omit `kind`.

#### Scenario: A valid Grok source is created and persisted

- **GIVEN** a create payload with kind `grok_subscription`, the fixed public
  endpoint, Responses enabled, and one `grok/<slug>` model carrying
  `upstream_model`
- **WHEN** the operator creates the source
- **THEN** the stored source and the API response report kind
  `grok_subscription`, the fixed endpoint, no stored API key, Responses
  enabled, and every other route-shape capability disabled

#### Scenario: Another endpoint or an API key is rejected

- **GIVEN** a create payload with kind `grok_subscription` whose endpoint is
  not the fixed public endpoint, or which carries a source API key
- **WHEN** the operator creates the source
- **THEN** the request fails with a model-source validation error and no
  source is stored

#### Scenario: The OpenAI-compatible default is unchanged

- **GIVEN** a create payload without `kind`
- **WHEN** the operator creates the source
- **THEN** the source is created with kind `openai_compatible` and the same
  fields, defaults and validation as before this kind existed

### Requirement: Grok subscription sources support Responses streaming only

A `grok_subscription` source MUST support Responses and MUST NOT support chat
completions, audio transcriptions, embeddings, decisions, or system one. On
create, omitted capability fields MUST take the kind defaults (Responses
enabled, everything else disabled) instead of the OpenAI-compatible schema
defaults, and an explicitly contradictory value MUST be rejected. On update,
a payload that would break the invariant MUST be rejected.

#### Scenario: Omitted capabilities take the kind defaults

- **GIVEN** a create payload with kind `grok_subscription` that omits the
  capability flags
- **WHEN** the source is created
- **THEN** it supports Responses and does not support chat completions, audio
  transcriptions, embeddings, decisions, or system one

#### Scenario: A contradictory capability is rejected on create and update

- **GIVEN** a payload that sets chat completions, audio transcriptions,
  embeddings, decisions, or system one to true, or disables Responses
- **WHEN** the operator creates or updates a `grok_subscription` source with
  it
- **THEN** the request fails with a model-source validation error

### Requirement: Grok subscription models use public grok/<slug> ids with a mandatory upstream mapping

Every model of a `grok_subscription` source MUST store the public exact id
`grok/<slug>` -- one slash, an alphanumeric slug that neither starts nor ends
with a separator -- and its `raw_metadata_json` MUST carry a non-empty string
`upstream_model` naming the upstream Grok model id the public id maps to. A
foreign id, a malformed slug, or a missing, blank, or non-string mapping MUST
be rejected on create and update.

#### Scenario: A valid model row is stored with its mapping

- **GIVEN** a model `grok/grok-code-fast-1` whose raw metadata sets
  `"upstream_model": "grok-code-fast-1"`
- **WHEN** the operator creates or updates the source
- **THEN** the stored row keeps the public exact id and the canonical JSON
  mapping, and the Grok catalog helper reads the same key

#### Scenario: A foreign id or missing mapping is rejected

- **GIVEN** a model id without the `grok/` prefix (or with a malformed slug),
  or raw metadata without a usable `upstream_model` string
- **WHEN** the operator creates or updates a `grok_subscription` source with
  it
- **THEN** the request fails with a model-source validation error

### Requirement: The source kind is immutable after creation

The update contract MUST reject an explicit `kind` that differs from the
stored kind -- in either direction -- and an omitted `kind` MUST leave the
stored kind untouched. A kind conversion is never coerced: an operator
creates a new source instead.

#### Scenario: A kind change is rejected

- **GIVEN** a stored source of either kind
- **WHEN** the operator updates it with a different explicit `kind`
- **THEN** the request fails with a model-source validation error and the
  stored kind is unchanged

### Requirement: Unknown kinds fail closed

The create contract MUST accept exactly the configured kinds
(`openai_compatible`, `grok_subscription`) and MUST reject any other value
with a model-source validation error.

#### Scenario: An unknown kind is rejected

- **WHEN** the operator creates a source with an unconfigured kind
- **THEN** the request fails with a model-source validation error

### Requirement: Grok subscription sources are routable on streaming Responses only

This change activates the kind's routing: the Responses selection paths SHALL
match `grok_subscription` sources, so an enabled, assigned Grok source with
the requested exact `grok/<slug>` model is served through the model-source
dispatch (refusals in the `model-source-routing` deltas). Every other route
shape, the catalog projection, and the catalog routes MUST stay gated to
`openai_compatible` sources: a Grok source is routable without appearing in
any client-visible model list.

#### Scenario: An enabled Grok source is selected only for streaming Responses

- **GIVEN** an enabled `grok_subscription` source declaring Responses support
  for `grok/<slug>`
- **WHEN** a streaming `/v1/responses` request names that model
- **THEN** the source is selected and the request is dispatched to it, while
  every other route shape still matches `openai_compatible` sources only

#### Scenario: Grok models stay out of the selection-visible model list

- **WHEN** the dashboard model list is built from enabled model sources
- **THEN** it contains no `grok/<slug>` entries from the Grok source

### Requirement: The Grok catalog helper maps public ids to upstream models

The narrow Grok catalog helper SHALL build catalog entries only from enabled
`grok_subscription` source models, SHALL use the public exact `grok/<slug>`
id as the entry slug, SHALL retain the `upstream_model` mapping in the raw
metadata, and SHALL strip `source_request_overrides` from the client-visible
raw metadata while reusing the OpenAI-compatible entry invariants.

#### Scenario: The helper maps an enabled Grok source model

- **GIVEN** an enabled `grok_subscription` source model whose raw metadata
  carries `upstream_model` and `source_request_overrides`
- **WHEN** the Grok catalog helper builds the entry
- **THEN** the entry slug is the public exact id, raw metadata retains
  `upstream_model`, and `source_request_overrides` is absent

### Requirement: The OpenAI-compatible catalog projection stays untouched

`source_models_to_upstream_models` MUST keep projecting only
`openai_compatible` sources, and the Grok helper MUST stay unwired from
catalog routes while routing is unactivated.

#### Scenario: The OpenAI-compatible projection ignores Grok sources

- **GIVEN** an enabled `grok_subscription` source
- **WHEN** the existing OpenAI-compatible catalog projection runs
- **THEN** it produces no entries for the Grok source

### Requirement: Model Sources UI edits Grok configuration explicitly

The model-source create dialog SHALL offer OpenAI-compatible and Grok types.
For Grok it SHALL pin the fixed endpoint, omit source API keys, enforce Responses
streaming, and edit one `grok/<public-id>=<upstream-model-id>` mapping per line.
Edit SHALL keep the kind read-only and persist changed upstream mappings without
sending a key. Existing OpenAI-compatible forms SHALL retain their behavior.

#### Scenario: Grok create submits mappings without a key

- **WHEN** an operator creates a Grok source with valid mapping lines
- **THEN** each model row carries its public id and upstream metadata and the request has no API key

#### Scenario: Mapping edit changes upstream identity

- **WHEN** an existing public id is assigned a different upstream model
- **THEN** the update includes that model row with the new mapping and no API key
