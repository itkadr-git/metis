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
