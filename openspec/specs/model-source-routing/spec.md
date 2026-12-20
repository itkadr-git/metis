# Model Source Routing Specification

## Purpose

Define capability-based routing and accounting for OpenAI-compatible model sources, including field-preserving embeddings forwarding.

## Requirements

### Requirement: Model sources declare an embeddings capability

Each model source MUST carry a persisted `supports_embeddings` boolean
capability flag. The flag MUST default to disabled, so a source created or
migrated without an explicit value MUST NOT be treated as embeddings-capable.
The model-source create, read, and update contracts MUST expose the flag, and
the stored value MUST survive a round trip through those contracts.

#### Scenario: existing sources default to disabled

- **GIVEN** a model source row that predates the embeddings capability
- **WHEN** the schema migration runs
- **THEN** the source reports `supports_embeddings` as disabled
- **AND** its existing chat-completions, responses, and audio-transcription
  routing is unchanged

#### Scenario: capability round-trips through the API

- **WHEN** a client creates or updates a model source with the embeddings
  capability enabled
- **THEN** reading the source back reports the capability as enabled

#### Scenario: omitted capability parses as disabled

- **WHEN** a model-source payload omits `supports_embeddings`
- **THEN** it parses as disabled rather than failing validation

### Requirement: Embeddings route only to capable model sources

The system SHALL expose `POST /v1/embeddings` and MUST serve it only from an
enabled model source of kind `openai_compatible` that declares the embeddings
capability and has the requested model enabled. Embeddings requests MUST NOT
fall back to subscription-backed accounts. When the caller presents an API key
restricted to a set of sources, selection MUST stay inside that set. Beyond
the validated `model` and `input` fields, the request payload MUST be
forwarded to the source verbatim.

#### Scenario: capable source serves the request

- **GIVEN** an enabled model source declaring the embeddings capability with
  the requested model enabled
- **WHEN** a client posts to `/v1/embeddings`
- **THEN** the proxy forwards the payload to that source's `/embeddings`
  endpoint and returns the upstream JSON response

#### Scenario: no capable source is a model error

- **GIVEN** no enabled model source declares the embeddings capability for
  the requested model
- **WHEN** a client posts to `/v1/embeddings`
- **THEN** the proxy returns 404 with an OpenAI-format error envelope using
  code `model_not_found`
- **AND** the request is not routed to a subscription-backed account

#### Scenario: source-restricted API key cannot escape its set

- **GIVEN** an API key restricted to a set of model sources
- **WHEN** the only embeddings-capable source for the model is outside that
  set
- **THEN** the proxy returns `model_not_found`

### Requirement: Embeddings usage settles limited keys fail-closed

Embeddings responses MUST be inspected for prompt and total token usage. When
the caller's API key requires usage for settlement and the source response
reports none, the proxy MUST fail closed with `usage_unavailable` rather than
serving unmetered traffic.

#### Scenario: missing usage fails closed for a limited key

- **GIVEN** an API key whose reservation requires reported usage
- **WHEN** the model source returns an embeddings response without a usage
  object
- **THEN** the proxy returns an error envelope using code `usage_unavailable`
- **AND** records an error request log

### Requirement: Embeddings attempts write one request-log row

Every embeddings attempt dispatched to a model source MUST produce one
request-log entry, `success` on a forwarded response and `error` on a
forwarding, usage, or settlement failure, carrying the upstream status code
when the source returned an HTTP response and recording it absent when the
attempt failed earlier. A request rejected before source selection succeeds
MUST NOT produce a request-log entry.

#### Scenario: forwarding error propagates the upstream status

- **WHEN** the model source returns an error status for an embeddings request
- **THEN** the proxy returns an OpenAI-format error envelope with that status
- **AND** records an error request log carrying the upstream status code

#### Scenario: transport failure records an attempt without an upstream status

- **WHEN** the request to the model source fails before any HTTP response is
  received
- **THEN** the proxy records an error request log for the attempt with no
  upstream status code

#### Scenario: unroutable model is not a logged attempt

- **GIVEN** no enabled model source declares the embeddings capability for
  the requested model
- **WHEN** a client posts to `/v1/embeddings`
- **THEN** the proxy returns the `model_not_found` envelope without writing a
  request-log entry
- **AND** no reservation is consumed for the rejected request

### Requirement: Embeddings source forwarding preserves field presence

For source-routed `POST /v1/embeddings` requests, the system MUST preserve both
the values and presence of fields beyond the validated `model` and `input`
fields. A field explicitly supplied as null MUST be forwarded as null, a field
omitted by the client MUST remain absent, and a non-null field MUST be forwarded
unchanged. This forwarding behavior MUST NOT change reservation settlement or
request-log metadata.

#### Scenario: explicit null extras remain present

- **WHEN** a client supplies `dimensions: null` and `user: null` in a
  source-routed embeddings request
- **THEN** the compatible source receives both keys with null values

#### Scenario: omitted extras remain absent

- **WHEN** a client omits `dimensions` and `user` from a source-routed
  embeddings request
- **THEN** the compatible source payload does not contain either key

#### Scenario: non-null extras and accounting remain unchanged

- **WHEN** a client supplies non-null embedding extras through a limited API
  key
- **THEN** the compatible source receives those values unchanged
- **AND** the reservation settles from reported usage
- **AND** the successful request log retains its model-source metadata and
  token counts

### Requirement: Recorded Responses ownership precedes disabled-source denial

The HTTP Responses endpoints MUST preserve a recorded subscription owner for a previous response before returning model_source_disabled. If ownership lookup fails, they MUST return the ordinary sanitized owner lookup error.

#### Scenario: Recorded subscription anchor for a disabled source model

- **GIVEN** a recorded owner for a previous response and a disabled source claiming the requested model
- **WHEN** a client continues that response
- **THEN** the request stays on its subscription path

### Requirement: Owner-unavailable stream health preserves the recovery cause

The service SHALL use the original upstream error code for account-health
recovery when a Responses stream rewrites an upstream failure to
`previous_response_owner_unavailable`. The rewrite MUST NOT change
source-ownership selection, owner pinning, or stale-anchor matching.

#### Scenario: Owner-unavailable rewrite records original recovery code

- **WHEN** an upstream Responses failure with an account-recovery code is
  rewritten to `previous_response_owner_unavailable`
- **THEN** account health receives the original upstream code
- **AND** source ownership and stale-anchor classification remain unchanged

### Requirement: Registered turn-state ownership precedes HTTP Responses source routing

HTTP Responses MUST give API-key-scoped subscription turn-state evidence
precedence over model sources, even without a previous response ID. The
bridge MUST apply its existing recovery policy to a missing alias or a
retired owner and fail closed if the required owner is missing without
retirement evidence.

#### Scenario: Registered turn state with a source model

- **GIVEN** a registered turn-state owner and a source model
- **WHEN** a Responses request supplies that token without a previous response ID
- **THEN** the subscription owner receives the request even if the source is disabled

#### Scenario: The alias is missing but the latest turn state matches

- **WHEN** the bridge receives a turn-state token with no alias row
- **AND** a durable session in the same API-key scope records the token as its latest turn state
- **THEN** the subscription bridge resolves the session before any model source can receive the request

#### Scenario: The turn-state owner was retired

- **WHEN** a durable turn-state lookup records retirement
- **THEN** the bridge runs its ordinary recovery without sending the request to a model source

#### Scenario: Latest turn state matches distinct account owners

- **GIVEN** no alias row exists for the requested turn-state token
- **AND** eligible durable sessions in the same API-key scope record the token for different accounts
- **WHEN** HTTP Responses resolves the turn-state owner
- **THEN** it fails closed with `continuity_owner_conflict` before dispatch

#### Scenario: A retired row also records a live owner's latest turn state

- **WHEN** same-scope durable rows record the token and only one has a live owner
- **THEN** the bridge preserves the live owner even if the retired row is newer

### Requirement: Grok subscription sources serve streaming Responses only

The Responses selection paths SHALL match `grok_subscription` sources
alongside `openai_compatible` sources: an enabled Grok source declaring the
requested exact `grok/<slug>` model with streaming support SHALL be selected
for a streaming Responses request, inside the API key's assigned sources and
exact allowlist. Every other route shape and the OpenAI-compatible catalog
projection MUST keep matching `openai_compatible` sources only, and Grok
sources MUST stay out of client-visible lists.

#### Scenario: An enabled assigned Grok source serves a streaming request

- **GIVEN** an enabled `grok_subscription` source declaring streaming
  Responses support for `grok/grok-code-fast-1`, and an API key assigned to
  that source
- **WHEN** the client posts `stream: true` `/v1/responses` for that model
- **THEN** the request is dispatched to the Grok source, the public model id
  governs policy, settlement and the request log, and the upstream model id
  appears in the relayed payload only

#### Scenario: A disabled Grok source is refused without a subscription fallback

- **GIVEN** a `grok_subscription` source, or one of its models, that an
  operator disabled
- **WHEN** a client requests its `grok/<slug>` model
- **THEN** the proxy answers `503 model_source_disabled` naming the Grok
  subscription model source and never dispatches the request to a
  subscription account

#### Scenario: Non-Responses shapes stay gated to OpenAI-compatible sources

- **GIVEN** an enabled `grok_subscription` source
- **WHEN** a chat completions, audio transcription, embeddings, decisions, or
  system one request names one of its `grok/<slug>` models
- **THEN** no Grok source is selected for that request

#### Scenario: Grok models stay out of client-visible model lists

- **GIVEN** an enabled `grok_subscription` source exposing
  `grok/grok-code-fast-1`
- **WHEN** any client-visible model list is built
- **THEN** it contains no entry for the Grok source's models

### Requirement: Unsupported Grok shapes are refused before account selection

A request whose model candidates carry the reserved `grok/` public id prefix
is Grok-owned and MUST never reach a subscription account. When the shape is
one the Grok slice cannot serve -- `stream: false`, a `previous_response_id`,
an `input_file` reference, a terminal compaction trigger, or an opaque
turn-state token -- the route SHALL answer `400` before any account selection
with `model_source_streaming_required`,
`model_source_continuity_unsupported`, or `compaction_unsupported`.

#### Scenario: A non-streaming request is refused

- **GIVEN** an enabled Grok source serving the requested model
- **WHEN** a client posts `/v1/responses` with `stream: false`
- **THEN** the proxy answers `400 model_source_streaming_required`, no
  reservation is consumed, and no account is selected

#### Scenario: Continuity-bearing shapes are refused

- **GIVEN** a Grok-owned request carrying a `previous_response_id`, an
  `input_file` reference, or an opaque turn-state token
- **WHEN** the client posts it
- **THEN** the proxy answers `400 model_source_continuity_unsupported`

#### Scenario: A compaction trigger is refused

- **GIVEN** a Grok-owned request whose input ends with a compaction trigger
- **WHEN** the client posts it
- **THEN** the proxy answers `400 compaction_unsupported`

### Requirement: Ungoverned Grok-owned misses are refused with their own verdict

After the ordinary selection and the disabled-source denial both miss a
Grok-owned request, the route SHALL distinguish the remaining misses instead
of falling through: nobody declares the model (`404 model_not_found`), a
source declares it outside the key's source scope (`403
model_source_not_assigned`), or the source cannot serve the shape (`503`).
Refusals are fixed-text and name no source identifier; a request without a
`grok/`-prefixed candidate keeps the existing path unchanged.

#### Scenario: Unknown, disabled, and unassigned Grok models never fall through

- **GIVEN** a `grok/<slug>` model that no Grok source declares, that only a
  disabled source declares, or that only a source outside the API key's
  assignment scope declares
- **WHEN** the client requests it over `/v1/responses`
- **THEN** the proxy answers `404 model_not_found`, `503
  model_source_disabled`, or `403 model_source_not_assigned` respectively,
  and the request is never dispatched to a subscription account

#### Scenario: Requests without a Grok-owned candidate are untouched

- **GIVEN** a request whose model candidates carry no `grok/` prefix
- **WHEN** the refusals run
- **THEN** they answer nothing and spend no database query

### Requirement: The WebSocket transport bounces Grok-owned models to HTTP

The WebSocket source-ownership lookup SHALL treat every `grok/<slug>`
candidate as source-owned whether or not a source declares it, so the turn
fails with the service-level HTTP-transport bounce and the client falls back
to HTTP, where the specific refusal answers. A WebSocket `response.create`
for a Grok-owned model carrying a continuity anchor or an account-pinned
input SHALL fail the create with `400 model_source_continuity_unsupported`.

#### Scenario: An unknown Grok id still bounces to HTTP

- **GIVEN** a `grok/<slug>` model that no configured source serves
- **WHEN** a WebSocket turn requests that model
- **THEN** the transport guard answers the HTTP-transport failure so the
  client retries over HTTP, where `404 model_not_found` answers

#### Scenario: A continuity-bearing create fails the turn

- **GIVEN** a WebSocket `response.create` for a Grok-owned model with a
  `previous_response_id` or an opaque turn-state token
- **WHEN** the frame is prepared
- **THEN** the turn fails with `400 model_source_continuity_unsupported` and
  no account is selected

### Requirement: Grok-owned dispatches keep the public model everywhere but the wire

The public exact model id SHALL govern API-key policy, admission,
reservation settlement, cost, and the request-log row of a Grok-owned
dispatch. The upstream model id from the source model's `upstream_model`
mapping SHALL be substituted into the relayed wire payload only, after source
payload shaping; a source that lost its mapping SHALL fail closed before any
account is acquired.

#### Scenario: The wire payload carries the upstream id, the policy the public one

- **GIVEN** a Grok source model mapping `grok/grok-code-fast-1` to
  `grok-code-fast-1`
- **WHEN** a request is dispatched
- **THEN** the relayed payload names `grok-code-fast-1` while policy,
  settlement and the request log keep `grok/grok-code-fast-1`

#### Scenario: A source that lost its mapping fails before account use

- **GIVEN** a Grok source model whose `upstream_model` mapping is unusable
- **WHEN** a request is dispatched to it
- **THEN** the proxy answers `502 invalid_upstream_response` and acquires no
  provider account

### Requirement: Grok-owned attempts write one honest request-log row

Each dispatched Grok-owned attempt SHALL produce exactly one request-log row
attributed to the model source with `grok_cli_http` as the upstream
transport, the public model, the observed usage, and the honest upstream
status -- on success, on a mapped pre-open error, on a truncated stream, and
on an abandonment alike. Token values SHALL never appear in logs or error
text.

#### Scenario: A success settles the reservation from relayed usage

- **GIVEN** a Grok-owned stream that ended with a success terminal carrying
  usage
- **WHEN** the attempt settles
- **THEN** the row is `success` with the relayed usage and upstream status
  `200`, and the API-key reservation finalizes at that usage

#### Scenario: A truncated stream and an abandonment stay honest

- **GIVEN** a stream that ended without a terminal, or a client that left
  before the body
- **WHEN** the attempt ends
- **THEN** the row records `model_source_stream_truncated` as an error with
  the reservation released, or the abandonment as `cancelled`, each exactly
  once

### Requirement: Serving a Grok-owned request acquires one pool lease

The Grok-owned opener SHALL acquire one ACTIVE Grok provider account through
the provider serving pool and settle that lease exactly once per attempt. An
empty pool SHALL answer `503 grok_no_active_account`, and an unusable egress
route SHALL answer `502 model_source_unreachable`, both before any relay
traffic and with the API-key reservation released. Egress SHALL use the
resolved service upstream-proxy route, falling back to direct egress only
when upstream proxy routing is disabled.

#### Scenario: An empty pool answers without consuming the reservation

- **GIVEN** no ACTIVE Grok provider account
- **WHEN** a Grok-owned request is dispatched
- **THEN** the proxy answers `503 grok_no_active_account`, releases the
  reservation, and writes one error request-log row

#### Scenario: Direct egress stays an explicit degradation

- **GIVEN** upstream proxy routing disabled in the dashboard settings
- **WHEN** the opener resolves egress
- **THEN** no route resolves and the relay is sent on the shared pooled
  session, matching the account-serving policy

### Requirement: Serving-lease health keys on the upstream outcome

Lease health SHALL settle exactly once: a success terminal credits the
account; a credential rejection moves it to `reauth_required` through the
pool's conditional transition; rate-limit and quota failures cool it down;
other upstream-side mapped failures cool it as transient. A client departure
-- during the open, before the first body write, or mid-stream -- is
release-equivalent and MUST NOT demote the account.

#### Scenario: Upstream rejections map and update pool health

- **GIVEN** the Grok upstream rejecting the open with a rate limit, or with
  rejected credentials
- **WHEN** the adapter maps the failure
- **THEN** the client receives `429 grok_rate_limited` or `502
  model_source_credentials_error` (never `401`/`403`), the row keeps the
  upstream status, and the account cools down or moves to `reauth_required`

#### Scenario: Client departures never demote the serving account

- **GIVEN** a client that disconnects during the open, before the body, or
  after delivered content
- **WHEN** the attempt is abandoned
- **THEN** the relay is released, the row records the cancellation or the
  dispatch policy's settlement, and the account's health is unchanged

### Requirement: The Grok slice serves one attempt per request

The adapted stream SHALL keep the adapter's overall deadline and the source
idle and size bounds. A failed Grok-owned attempt SHALL surface its mapped
failure to the client; this slice SHALL NOT automatically retry the request
on another account.

#### Scenario: A truncated stream ends the attempt without a retry

- **GIVEN** a relay that breaks off without a terminal after delivering
  content
- **WHEN** the stream ends
- **THEN** the client receives the synthesized failure event, the row records
  `model_source_stream_truncated`, the reservation is released, the account
  cools down as transient, and no second relay call is made

### Requirement: Grok compaction is refused on every compact surface

The compact routes SHALL NOT select a `grok_subscription` source for remote
compaction. A compact request for a Grok-owned model SHALL be answered with
the same disabled-source, assignment, or unknown-model refusals as the
Responses routes, or with `400 compaction_unsupported` when a live Grok
source claims the model, and MUST NOT enter the subscription compact flow.

#### Scenario: A compact request for a served Grok model is refused

- **GIVEN** an enabled, assigned Grok source serving the requested
  `grok/<slug>` model
- **WHEN** a client posts a compact request for it
- **THEN** the proxy answers `400 compaction_unsupported` and the
  subscription compact flow never runs
