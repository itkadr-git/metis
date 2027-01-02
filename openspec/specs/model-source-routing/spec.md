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

### Requirement: Grok reasoning state must resolve to one eligible owner

An authenticated Grok Responses request replaying opaque reasoning state MUST use only the credential generation that issued every supplied block in the same key, permission, source and model scope. Only successfully settled outputs may establish ownership. The worker MUST bound ownership lifetime and capacity, keep state out of diagnostics and forbid spillover even with soft affinity disabled.

#### Scenario: An eligible owner serves a continuation

- **WHEN** a caller sends a previously issued `reasoning.encrypted_content` block in full history on either HTTP route
- **THEN** the gateway uses its original eligible grant for JSON or SSE regardless of soft preferences
- **AND** ordinary stateless turns can still use other free accounts

#### Scenario: State is unknown, out of scope or ambiguous

- **WHEN** a reference was never successfully issued here, was evicted, expired, belongs to another access scope, or conflicts with another owner
- **THEN** the gateway rejects it with `400 model_source_continuity_unsupported` before reserving usage or selecting an account

#### Scenario: The owner is busy or unavailable

- **WHEN** the original grant is busy, paused, cooled, replaced or no longer supports the mapped model
- **THEN** a busy owner yields `503 model_source_busy` and an ineligible owner yields `503 grok_owner_unavailable`
- **AND** the request releases its reservation without contacting a different account

### Requirement: Grok rejects unsupported remote input state before selection

Both Grok Responses routes SHALL reject unsupported references to stored items and hosted tool state before account selection or usage reservation. Ordinary function declaration parameters and textual function outputs MUST remain data.

#### Scenario: A stateless continuation attempts to use a hosted object

- **WHEN** the input contains an item reference, a hosted container, a vector store reference or remote MCP state
- **THEN** the gateway returns `400 model_source_continuity_unsupported` without dispatching to any account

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

### Requirement: Grok tool choices survive capability filtering

Both Grok HTTP Responses routes SHALL preserve `tool_choice: none` on the wire, even if filtering drops all tool definitions. Forced choices and allowed sets MUST remain restricted to effective declared tools. An impossible choice MUST return `400 grok_tool_choice_unavailable` with `param: tool_choice` before source admission, reservation or account selection. Filtering MUST NOT add search tools based on an unknown plan.

#### Scenario: An unsupported search declaration is removed

- **WHEN** a caller disables tool execution and all declared tools are unsupported
- **THEN** the gateway omits the unsupported tools, parallel-call flag and associated includes while retaining the prohibition

#### Scenario: The permitted subset is empty

- **WHEN** the selected function is missing or filtering removes the last permitted choice
- **THEN** the request fails locally without invoking an alternate tool or exposing submitted data

#### Scenario: A provider returns a call despite the prohibition

- **WHEN** a disabled tool is invoked in a provider item, argument event or terminal output
- **THEN** the gateway rejects the exchange without forwarding the call or charging a successful turn

### Requirement: Grok function parameter schemas omit unsupported Unicode patterns

When a function schema in `tools`, `additional_tools` or `tool_search_output` contains an unescaped Unicode property escape (`\p{...}` or `\P{...}`), Grok Responses routes SHALL replace it with a relaxed structural schema preserving only types, annotations and object properties. Unaffected schemas, the original payload and non-Grok behavior MUST be preserved.

#### Scenario: An incompatible pattern occurs in a function declaration

- **WHEN** a top-level, supplemental or tool-search result declaration uses a Unicode property escape in a parameter `pattern`, including nested object or array subschemas outside negation
- **THEN** the outbound Grok payload preserves the declaration and its types, annotations, object property names and structure without composition, negation, references or regex constraints
- **AND** the submitted payload retains its original schema

#### Scenario: An incompatible pattern occurs under negation

- **WHEN** an affected schema contains `oneOf`, `not` or reference keywords that could become stricter or dangling after partial normalization
- **THEN** the relaxed schema omits those constructs instead of changing their meaning
- **AND** the submitted payload retains its original schema

### Requirement: Grok tool change diagnostics preserve conversation identity

Grok SHALL distinguish unchanged, reordered and changed effective tool declarations within a scoped conversation. Only a successful turn may establish a comparison baseline. Diagnostic events MUST omit client and account identifiers, cache keys, tool and instruction content. An observation MUST NOT change wire order, select an account or override provider cache counters.

#### Scenario: The client changes a function schema between turns

- **WHEN** an authenticated conversation repeats a declaration, changes only field order, then changes a parameter type
- **THEN** diagnostics distinguish the three changes while the same conversation keeps its isolated cache key

### Requirement: Grok stateless tool history uses exact call identifiers

For JSON and SSE on both HTTP Responses routes, Grok SHALL validate normalized `function_call` and `function_call_output` items by exact nonblank `call_id` within each submitted history. Each call MUST have one later result. The gateway SHALL preserve chronological input, string or list results, instructions and function declarations through source projection. Model access and continuity checks precede pairing.

#### Scenario: Two parallel calls return in reverse order

- **GIVEN** a client sends prior messages and two function calls A and B
- **WHEN** B's result is supplied before A's result, with IDs distinct from the output item IDs
- **THEN** the provider receives both pairs in the supplied order with their original identifiers, arguments and results
- **AND** the client gets one final response, with one upstream attempt and one usage settlement for that turn

#### Scenario: Invalid or ambiguous history

- **WHEN** an output has an unknown, missing, blank, non-string, repeated or forward-referenced ID, a call ID is repeated, or a call lacks its output
- **THEN** the gateway returns `400 invalid_tool_call_history` with type `invalid_request_error` and an input field reference before admission, reservation or account selection
- **AND** the error omits submitted IDs and content, including when a key enforces Grok or the input came from converted messages

#### Scenario: Remote conversation state

- **WHEN** a caller supplies a remote `conversation` reference for a Grok model
- **THEN** the gateway returns `400 model_source_continuity_unsupported` before dispatch and requests full conversation input

#### Scenario: Per-source overrides preserve the validated history

- **WHEN** Grok model overrides attempt to replace input, instructions, tool choices, function declarations or parallel-call settings, or inject messages or continuity references
- **THEN** the submitted normalized history and tool configuration govern the exchange, including omitted fields
- **AND** other source options still merge according to normal source policy

### Requirement: Grok streams expose completed function calls exactly once

Grok SSE SHALL expose an identified, completed function call through one `response.output_item.added` and one `response.output_item.done` before the final response, including when a provider only sends the completed item or completed response. Existing argument events and interleaving MUST retain their original associations. The adapter MUST NOT start a tool from an incomplete or failed response, generate a call identifier or retry the request.

#### Scenario: An upstream omits a function lifecycle boundary

- **WHEN** a provider sends a complete function call only at item completion or in `response.completed`
- **THEN** the client sees the missing item boundaries with matching index, item ID, call ID, name and arguments, followed by one final answer

#### Scenario: The source already streamed its calls

- **WHEN** two functions were already streamed with their argument deltas and final items
- **THEN** the final output does not replay either function or duplicate any deltas

#### Scenario: An argument fragment lacks a usable stream identity

- **WHEN** a provider identifies an argument event only by output index or only by item ID
- **THEN** a previously opened function supplies the matching stream identity for that event
- **AND** unbound or contradictory argument fragments are withheld; after a gap, affected calls resume with complete arguments, never a partial suffix

#### Scenario: An incomplete or failed response contains a function

- **WHEN** a terminal reports failure or incomplete generation with a function in its output
- **THEN** the gateway does not synthesize a call from that terminal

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

### Requirement: Grok explicit conversations isolate the upstream cache key

For Grok JSON and SSE Responses the gateway SHALL replace a client cache key with an opaque identity scoped to the authenticated key, effective access, source, public and mapped model and conversation. It MUST prefer explicit identity over history matching and omit the key without an authenticated tenant or eligible conversation. Source overrides MUST NOT supply the identity. Client-visible events MUST omit provider echoes of the routing key.

#### Scenario: Explicit identity crosses formats

- **WHEN** the same tenant continues a session on the other HTTP route or switches between JSON and SSE
- **THEN** the provider sees the same isolated key, even if a different account handles the turn
- **AND** changing the tenant, model, access scope or conversation selects a different key

#### Scenario: Common instructions are insufficient

- **WHEN** unrelated requests share instructions without an explicit conversation
- **THEN** the gateway does not infer a shared session from those instructions

### Requirement: Grok transcript matching requires scoped evidence

Authenticated Grok Responses without an explicit conversation MAY reuse an isolated key only on a unique exact overlap of bounded prior-turn digests within the same access, model and full-instruction scope and affinity lifetime. A miss on eligible history MUST select a fresh key and record a reset without logging content or identifiers. The worker MUST publish only successfully settled windows and prevent stale completions from replacing newer history.

#### Scenario: The caller extends and trims its conversation

- **WHEN** at least four contiguous items at the end of one successful history match the beginning of the next retained window, or both windows are identical
- **THEN** an unambiguous in-scope continuation reuses the same cache key for JSON and SSE
- **AND** the preferred account remains subject to normal eligibility and occupancy rules

#### Scenario: A summary or competing histories invalidate the evidence

- **WHEN** a caller supplies a summary with no verified overlap or a window matching multiple histories
- **THEN** the gateway records a reset and uses a separate identity

#### Scenario: Two turns extend one successful history

- **WHEN** a competing branch settles first or another branch is cancelled or rejected
- **THEN** a late or unsuccessful completion cannot displace the successful branch

### Requirement: Grok explicit session affinity is a bounded preference

With sticky threads enabled the worker SHALL prefer a prior successful account for an explicit session within the configured cache affinity lifetime. The worker MUST bound preferences, recheck account and model eligibility, and use fair selection among remaining free candidates. Temporary occupancy MUST NOT move an established preference. Disabling soft affinity MUST preserve cache isolation and all hard continuity checks.

#### Scenario: Concurrent use and recovery

- **WHEN** a continuing dialogue's preferred account is busy and a free eligible alternate is available
- **THEN** the alternate can serve this stateless turn and the next turn prefers the original account once free

#### Scenario: Selection excludes ineligible accounts

- **WHEN** a preference is expired, disabled or its account is ineligible
- **THEN** the request follows normal selection without granting any new access
- **AND** a failure or cancellation cannot establish a preference

### Requirement: Grok dispatch excludes occupied accounts per worker

Both Grok Responses formats SHALL claim one available provider-account identity per upstream attempt on a worker. Eligibility MUST require active, unexpired credentials outside cooldown and, for managed sources, a current grant confirming the mapped model. Selection SHALL exclude occupied identities before decryption and retain fair ordering among free candidates. An account claim is independent of the source concurrency limit.

#### Scenario: Another eligible account is available

- **WHEN** a Grok request is still open and another arrives for a supported model
- **THEN** only an eligible free account may serve it, even when the requests use different models, keys, routes or formats

#### Scenario: All eligible accounts are occupied

- **WHEN** every otherwise eligible Grok identity is in use
- **THEN** the gateway returns `503 model_source_busy` with `Retry-After: 1`, releases the key reservation and source admission, and records one local refusal without opening a relay or changing health
- **AND** when no eligible identity exists at all the response remains `503 grok_no_active_account`

### Requirement: Only the current Grok lease can free its account

A worker SHALL release an exclusive claim on every completion, failure and cancellation, including interrupted acquisition, a failed open, transport teardown before iteration and failure of a conditional reauthorization write. A delayed or repeated release MUST NOT free a newer lease. Upstream use MUST end before the account becomes available again.

#### Scenario: The caller leaves before or during a response

- **WHEN** the relay closes after the client disconnects
- **THEN** a healthy account can serve the next request, without a cooldown or leaked claim

#### Scenario: Direct close during partial consumption

- **WHEN** a caller closes the transport after the first frame while retaining the body iterator
- **THEN** the account becomes available after relay teardown without waiting for garbage collection, and closing the old iterator later cannot free a subsequent claim

#### Scenario: Eligibility changes while a request waits for egress

- **WHEN** an account is paused, removed, requires reauthorization, expires, changes credential generation or loses the mapped model before the post-egress eligibility check
- **THEN** the gateway MUST refuse the stale lease with `503 grok_account_changed` before opening the relay, release its claim and reservation without penalizing the account and allow a fresh request to select again
- **AND** a store failure during initial selection or the final check SHALL return `503 model_source_lookup_unavailable` without exposing store details, opening a relay or penalizing an account

#### Scenario: An old lease settles again

- **WHEN** a late release arrives after the same account has been acquired again
- **THEN** the replacement lease retains exclusive use until its own settlement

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

### Requirement: Grok route ownership survives catalog failures

A reserved `grok/` candidate, including the effective model enforced by a key, SHALL stay within Grok routing. WebSocket SHALL decide Grok ownership before source lookup. Failed native and v1 HTTP Responses or compact source lookups SHALL return `503 model_source_lookup_unavailable` with a safe error. These failures MUST NOT select Codex accounts, call another source or charge the key.

#### Scenario: Catalog failure at any HTTP lookup

- **WHEN** the enabled, disabled or ownership lookup for a Grok model fails
- **THEN** the gateway returns the fixed 503 error before admission and omits internal details

#### Scenario: Grok on a fresh or reused WebSocket

- **WHEN** the source database is unavailable and a Grok turn is submitted
- **THEN** the existing HTTP-transport guard handles the turn without querying the catalog or sending it to the subscription upstream
- **AND** ordinary non-reserved names keep their current lookup-failure policy

### Requirement: Grok Chat Completions requests are refused explicitly

The Chat Completions endpoint SHALL reject an effective Grok model with `400 model_source_chat_unsupported` after normal access validation and before selecting any upstream or reserving key usage. The error SHALL direct the caller to Responses.

#### Scenario: Both accepted chat request shapes

- **WHEN** a caller supplies messages or Responses-style input, with streaming enabled or disabled, for a direct or key-enforced Grok model
- **THEN** the proxy returns the explicit refusal even when a generic source advertises the same name

### Requirement: Compatible source logs preserve cache observations

Compatible Chat Completions and native and v1 HTTP Responses SHALL log a provider-reported integer cached input from zero through the input count inclusive with `cacheReported=true` in JSON and SSE. Missing, malformed and out-of-range counts MUST yield `cachedInputTokens=null` and `cacheReported=false`. Logging SHALL keep the existing key settlement and response passthrough rules. Historical rows with a null flag SHALL retain their existing interpretation.

#### Scenario: Explicit endpoints survive aggregation

- **WHEN** a compatible source reports a miss, a full hit and an omission on three successful requests
- **THEN** the filtered report counts three eligible requests and includes only the first two in the measured sample before and after folding

#### Scenario: A capped count is not evidence

- **WHEN** a source reports more cached tokens than input tokens
- **THEN** the normalized settlement count stays capped but the log and report treat the cache observation as unknown

### Requirement: Gemini API sources are scoped to a single project

An internal Gemini API source SHALL be identified by the selected project, support Responses only and use the fixed Gemini API service without source credentials. Explicit configuration SHALL add exact `gemini/<slug>` mappings only for models observed on the current approved account grant. It MUST preserve existing aliases, prices and disabled entries, reject conflicts atomically and leave client assignments unchanged.

#### Scenario: Explicit setup in two projects

- **WHEN** two projects use the same public model name for different confirmed models
- **THEN** each source resolves that name only within its own project and a source belonging to the other project fails validation
- **AND** neither configuration exposes a dedicated connector through generic management or public discovery

#### Scenario: A mapping already exists

- **WHEN** a refresh would reuse an existing public name for a different native model or replace an existing alias
- **THEN** the conflicting setup fails as a unit and keeps operator choices intact

### Requirement: Gemini pilot source preparation requires a separate confirmation

Only the initiating HTTPS administrator in an explicit pilot SHALL be able to preview the latest successful enrollment for five minutes and separately confirm its selected `gemini/<slug>` mapping. Preview MUST expose only the project label, declared API billing mode, public name and a single-use reference. Neither action SHALL call Google, assign a key, authorize spending or enable public routes. The ordinary server MUST omit both actions.

#### Scenario: An administrator chooses one of several observed models

- **WHEN** the administrator previews the completed attempt and explicitly confirms its current reference
- **THEN** only the selected streaming text mapping is added to the verified project and one setup success is audited
- **AND** enrollment and preview alone create no source, and the result exposes no private identifier or provider diagnostics

#### Scenario: A reference is changed, stale or used twice

- **WHEN** a caller supplies a different session, substitutes a model or project, omits explicit consent, repeats a confirmation or uses an expired offer
- **THEN** the request fails without a new setup or success audit
- **AND** a later sign-in on the same session supersedes the earlier offer

### Requirement: Gemini pilot setup preserves existing client access

Pilot setup MUST require the same verified grant, current inventory, project policy and administrator at commit. Adding a mapping to a source already assigned to any client key SHALL fail atomically. An identical enabled mapping MAY be reused without modification. Disabled or conflicting mappings MUST remain intact and MUST NOT be reported as prepared.

#### Scenario: An existing source has a client

- **WHEN** the pilot would add a model to a source already assigned to a key, even one with model restrictions
- **THEN** preparation refuses the addition and the client retains its existing mappings and assignments
- **AND** a different project's assignments do not block preparation

#### Scenario: Authority changes or a mapping is disabled

- **WHEN** the owner grant, project, model confirmation or operator changes before setup finishes, or the selected entry is disabled
- **THEN** the pilot returns a fixed failure without changing the saved account, source settings or client access

### Requirement: Gemini pilot catalog access is a separate one-model decision

Only the authorized HTTPS pilot administrator with key read and assignment permissions SHALL be able to preview, explicitly confirm and revoke temporary visibility of one prepared public model for one existing key. Confirmation MUST bind the same session, owner grant, project, model and key generation. Access MUST expire within fifteen minutes and on worker shutdown. No action SHALL change ordinary assignments, limits or model restrictions, authorize spending or enable generation.

#### Scenario: An operator grants visibility

- **WHEN** the administrator confirms the current single-use preview within five minutes
- **THEN** only that key can discover the selected model, and the grant is audited
- **AND** a conflicting grant, stale reference, second session or repeated confirmation cannot replace the decision

#### Scenario: An operator withdraws access

- **WHEN** the administrator revokes the key's pilot access
- **THEN** its pending and active decision is withdrawn, an effective revocation is audited and an in-flight lookup cannot restore access
- **AND** the key's ordinary assignments and access to other sources are preserved

### Requirement: Private Gemini discovery rechecks current authority

The private pilot model list SHALL require a valid bearer key on the configured HTTPS origin even when general proxy authentication is optional. It SHALL return only a currently permitted public name for that exact key, subject, project and mapping, or an empty list. It MUST recheck the administrator, permit, account, model evidence, key restrictions and applicable pricing on reads. The ordinary assembly MUST omit the routes. Responses MUST exclude private metadata.

#### Scenario: A client reads after a policy change

- **WHEN** a key is rotated, its policy excludes the model or source, the owner loses access, the mapping changes or the pilot permission expires
- **THEN** discovery cannot disclose the old model even with a warm authentication cache
- **AND** a different client, another project or a dashboard cookie alone cannot obtain that visibility

#### Scenario: Revocation does not replace bearer authentication

- **GIVEN** a client has warmed the authentication cache and its temporary grant is revoked
- **WHEN** its key is deactivated before the next private catalog read
- **THEN** the response is an authentication error rather than a successful empty list

#### Scenario: A catalog read preserves expired limit counters

- **GIVEN** a valid key has an expired limit window and no active grant
- **WHEN** it reads the private catalog
- **THEN** the response contains an empty list
- **AND** the stored counter and reset deadline remain unchanged

#### Scenario: Saved model authority changes during review

- **WHEN** the source is disabled or its mapping or confirmed inventory changes while preview, confirmation or discovery awaits stored evidence
- **THEN** the operation fails closed or returns an empty list without releasing the stale model

#### Scenario: A client inspects the catalog

- **WHEN** an authorized client reads the private list
- **THEN** the browser receives a private non-cacheable response without a provider request or usage reservation
- **AND** the normal client catalog does not gain a Gemini entry

### Requirement: Gemini project approval survives storage waits

Gemini project setup SHALL recheck project approval after staging writes and before commit. Discovery, selection and resolution SHALL recheck approval after reading stored access and before returning a positive result. Missing, mismatched or unavailable authority MUST fail closed without selecting a substitute.

#### Scenario: Approval changes during storage access

- **WHEN** approval is withdrawn, points to a different project or becomes unreadable during setup or lookup
- **THEN** staged writes roll back and lookups cannot release stale access, even if a second project uses the same alias

### Requirement: Gemini discovery and dispatch share stored access checks

Internal Gemini discovery and dispatch SHALL use the intersection of explicit project approval, the live account grant and inventory, current key assignments and restrictions, and enabled source mappings. The adapter MUST reload these decisions during dispatch. A stale selection MUST fail without switching projects, sources or accounts. Discovery SHALL return only public names and supported capabilities.

#### Scenario: Access changes during lookup

- **WHEN** a key loses its source assignment, the original owner loses the model or the mapping changes before generation
- **THEN** the conversation is withheld and the claim is released
- **AND** discovery reflects the current permissions and model inventory

#### Scenario: Source access is revoked before completion

- **WHEN** the selected mapping or permission is revoked during a streamed response
- **THEN** the result fails without exposing a signed tool step

### Requirement: Gemini turns belong to one client key generation

Internal Gemini dispatch SHALL bind a selected turn to the current client credential generation as well as its key ID and access policy. Replacing the credential MUST invalidate the old selection at the next authorization check, even with identical assignments. Signed continuations, local conversation observations and image verification MUST be isolated by generation. The generation MUST stay private.

#### Scenario: Key rotation during model lookup

- **WHEN** the key is regenerated while Gemini model metadata is being retrieved
- **THEN** the adapter refuses the old turn before transmitting the conversation, releases the unused reservation and returns capacity

#### Scenario: Key rotation during settlement

- **WHEN** the key is regenerated after settlement commits and before publication
- **THEN** the client receives one failure without a successful terminal or signed call and the original debit stands exactly once

#### Scenario: A replacement key uses the same session

- **WHEN** the replacement credential retains the same key ID, assignments, project, model and session
- **THEN** the old signed step cannot be replayed and image reading, generation and editing each require fresh evidence
- **AND** a permitted fresh turn starts a distinct local conversation while retaining provider-reported cache usage

### Requirement: Internal Gemini project dispatch owns settlement and signed continuations

Internal Gemini dispatch SHALL claim capacity and enforce key limits before upstream I/O. It SHALL settle at most once. Signed calls require clean STOP, confirmed applicable settlement and renewed access on the original lease. Unconfirmed settlement, cancellation before publication, expired history or access loss MUST prevent success and tool issuance. All exits SHALL free capacity and attempt one log per admitted dispatch. Public Gemini routing MUST stay closed.

#### Scenario: Signed result continues in the same project

- **WHEN** a caller supplies a matching function result after a successful JSON or SSE project exchange
- **THEN** the next request replays the original signed call with the matching response without a manual history commit

#### Scenario: Finalization loses authority

- **WHEN** reservation settlement fails or the caller loses access while it is being settled
- **THEN** the rejected final batch yields a single failure and no replay evidence
- **AND** an already committed debit is neither repeated nor refunded

#### Scenario: Missing usage or interrupted dispatch

- **WHEN** a limited key receives no usage on an otherwise successful buffered response
- **THEN** the adapter fails with `usage_unavailable` and releases the reservation
- **AND** a limited stream follows the source estimate policy for missing usage or cancellation after delivered content, while a pre-content cancellation without usage releases the reservation

### Requirement: Gemini dispatch applies provider backoff after reservation release

Internal Gemini dispatch SHALL classify explicit rate, quota and server failures during model lookup or generation, including errors within HTTP 200. It MUST retain the claim through key release and apply the failure once only for a current grant after confirmed release or when no reservation applies. Cancellation before evidence, client limits and local errors MUST stay neutral. A paused route SHALL return a safe delay before generation without replay or owner substitution.

#### Scenario: Provider refusal and subsequent attempt

- **WHEN** the upstream responds with 429, structured quota exhaustion or 5xx, including a failure after STOP
- **THEN** the affected scope is paused after settlement and a new attempt during that pause receives a retry delay
- **AND** the error discloses no provider text, grant or project identity

#### Scenario: Stale or abandoned delivery

- **WHEN** a key release fails twice or the selected grant becomes stale during settlement
- **THEN** the account claim is released without applying a health change
- **AND** closing after the failure event preserves a previously classified refusal when release and grant checks succeed

### Requirement: Gemini conversations and selected accounts are separate local observations

Internal Gemini dispatch SHALL use an opaque conversation reference scoped to the explicit session, client key, access restrictions, project source and exact model mapping. It MUST NOT forward local session identifiers to generateContent or log them verbatim. It SHALL record a validated lease's available local account reference and selection reason under existing protected route visibility rules. Neither identity SHALL imply provider cache usage.

#### Scenario: Identical clients use different projects

- **WHEN** the same key and model send matching continuations to two projects, with absent or identical client headers
- **THEN** each project's turns share one local conversation reference distinct from the other project's reference
- **AND** the existing reports count both conversations before and after the hourly fold

#### Scenario: Refusal before lease validation

- **WHEN** a request fails before a current Gemini lease has been validated
- **THEN** the log contains no inferred provider account reference or route reason

### Requirement: Gemini API usage is measured separately from subscriptions

Gemini project logs SHALL identify `gemini_api`, source, key and public model, distinguish provider, estimated and unavailable usage, and preserve measured cache counts including zero separately from missing counts. A missing complete catalog valuation SHALL remain null. An applicable monetary limit MUST NOT settle using an unknown price as zero.

#### Scenario: Usage differs in cache reporting

- **WHEN** the provider reports a positive count, explicit zero or no cache count
- **THEN** the log preserves the corresponding count and availability flag without inferring a measurement from estimates or missing tariffs

### Requirement: Gemini API calls require explicit project authority

The internal Gemini API transport SHALL require a separately approved API project, a current scoped Gemini owner, a confirmed native model and an authorized egress route. It MUST check the exact model and generation method on the fixed Google service before sending contents, revalidate access after lookup, forbid redirects and never infer API payment authority from a subscription. Errors MUST keep credentials, project, upstream diagnostics and request data private.

#### Scenario: Authorization changes during model lookup

- **WHEN** a caller loses the selected grant, account, model, project, key or source access during lookup
- **THEN** generation is refused before sending the conversation and the exclusive claim is released

#### Scenario: Project cannot use the model

- **WHEN** the project is missing or unapproved, or the model lookup is denied, mismatched or lacks generation support
- **THEN** the caller receives a distinct safe reason and the transport sends no generation request

### Requirement: Gemini transport shares one bounded outcome

The internal adapter SHALL use the prepared request's delivery mode for one generation attempt. It MUST bound the exchange and validate media type, encoding, framing and size. JSON and SSE MUST share the projection, including the final usage. A malformed or interrupted stream, denial or access loss before finalization MUST prevent success and tool issuance. Any exit, including cancellation or a consumer leaving before the first event, SHALL release the response and claim.

#### Scenario: Stream ends after a provider failure

- **WHEN** valid text and STOP precede an error or broken frame in HTTP 200
- **THEN** exactly one failed terminal is delivered, collection raises its equivalent error and no function step is available

#### Scenario: Valid project and bounded response

- **WHEN** a current project and grant use a confirmed model and generation finishes normally
- **THEN** the caller receives the projected output with the public model and final measured usage
- **AND** the internal transport leaves publication of signed steps to the settlement owner

### Requirement: Gemini image reading requires scoped verification

The internal project catalog SHALL distinguish image input, generation, editing and partial frames. Enabling vision SHALL permit an explicit label check only. Ordinary project image inputs and discovery SHALL require the same current successful check for the approved owner grant, catalog observation, source, public and native model, key and access scope. Checks MUST be bounded in count and time. Text delivery and vision MUST NOT imply image output or previews.

#### Scenario: Explicit check and subsequent discovery

- **WHEN** an authorized caller explicitly checks an enabled vision mapping
- **THEN** the adapter sends one synthetic image through the normal project path, with the expected label only in its pixels
- **AND** only a completed, settled and currently authorized response with the exact visible label enables ordinary image input for that scope
- **AND** the attempt is logged as warmup and excluded from normal prefix observations

#### Scenario: No applicable evidence

- **WHEN** the check is absent, expired, superseded, unsuccessful or for a different scope
- **THEN** discovery withholds image input and ordinary image dispatch is refused before provider I/O while authorized text remains usable
- **AND** a configured restriction or an unavailable output operation has an explicit local reason

#### Scenario: Late failure or revocation

- **WHEN** the response ends in an error after a matching label, fails settlement or loses access before publication
- **THEN** no verification is published and no attempt is silently repeated
- **AND** the ordinary accounting rules still apply, including charges for a completed but incorrect label

### Requirement: Gemini catalog views respect each operation's prerequisites

Internal Gemini discovery SHALL combine current access and scoped checks with dispatch pricing prerequisites for the applicable dollar limit. It MUST distinguish disabled, pending, running, verified and unpriced operations and explain unavailable actions in Russian. Client projections SHALL use only public fields of one selected project and MUST NOT call the provider, reserve usage, expose private metadata or enable public routes.

#### Scenario: Key policy changes after verification

- **WHEN** a key acquires a global dollar limit or one for the exact public model and a required price is absent
- **THEN** the next discovery reports the affected operation as unpriced even after a successful check
- **AND** an unrelated model limit does not suppress it, and text and image-output prices are evaluated separately

#### Scenario: Clients read a checked mapping

- **WHEN** internal discovery is projected into the existing Responses client formats
- **THEN** the list, individual item and streaming catalog agree on the public alias, protocol, effective budgets, tools and verified image input
- **AND** only streaming mappings are in the native catalog, and neither unpriced text nor an inaccessible mapping is offered for Responses
- **AND** generation and editing each require their own verification and never imply image reading, a hosted image tool or partial frames

#### Scenario: A check is pending or unavailable

- **WHEN** an image check is running, expires, fails or has no applicable permission
- **THEN** that function is not advertised, the operator can distinguish the reason from success and a new check is not suggested during an existing one
- **AND** checking another operation cannot unlock this one

### Requirement: Gemini image operations use explicit modality pricing

Internal Gemini generation and editing SHALL use only the selected mapping's reviewed image rates for admission, valuation and settlement. Dollar reservations SHALL use the bounded token budgets at the highest configured input and output rates. Only consistent final usage MAY provide a price. The log SHALL retain the full estimate and the key SHALL debit the total truncated once to whole microdollars. The adapter MUST NOT publish rates or native billing metadata to clients.

#### Scenario: Mixed output and a final snapshot

- **WHEN** a generation or edit reports a complete TEXT and IMAGE output split, input, cache and thinking counters in JSON or the final SSE snapshot
- **THEN** the estimate prices the effective prompt once, the cached subset at its configured rate, the image tokens at the image rate, and the remaining output including thinking at the text rate
- **AND** a later local raster failure does not repeat or erase a completed debit

#### Scenario: A price cannot be established

- **WHEN** the rate card is missing, a required split is absent or inconsistent, or a cache discount cannot be determined
- **THEN** the recorded estimate is null, token-only keys retain measured usage and a dollar-limited request fails with no delivered file or silent retry
- **AND** a dollar-limited attempt without rates is refused before provider I/O

#### Scenario: Rates change or a mapping is refreshed

- **WHEN** a reviewed tariff changes before generation or an existing mapping is rediscovered
- **THEN** stale admission cannot send content under different rates and configuration refresh preserves operator pricing

### Requirement: Gemini image operations require independent verification

Internal Gemini generation and single-image editing SHALL each require an explicit mapping and separate current evidence for the approved grant, catalog observation, key access and model. Only an explicit warmup with a verified result SHALL provide evidence. A successful edit probe MUST show the requested change. Neither operation SHALL confer reading, preview or other output capabilities. Public connector scope MUST remain closed.

#### Scenario: An operation is checked on one mapping

- **WHEN** generation or editing succeeds on its fixed synthetic check
- **THEN** only that operation becomes available on the checked scope and discovery itself performs no generation
- **AND** a missing, expired, wrong or revoked check withholds ordinary dispatch before provider I/O

#### Scenario: Unsupported intent

- **WHEN** a caller requests masks, multiple outputs, partial frames, an invalid original or an unapproved operation
- **THEN** the adapter refuses locally before reserving usage or contacting the provider

### Requirement: Gemini delivers one verified final raster

The image adapter SHALL send one prompt and, for editing, one verified original. It SHALL preserve the bytes of a single complete visible PNG, JPEG or WebP, reporting the detected format. Output MUST wait for STOP, clean EOF, bounded off-loop decoding, settlement and current authorization. It MUST omit thoughts, signatures, provider links and diagnostics. Ordinary text turns MUST continue to reject image output.

#### Scenario: Generated and edited files in JSON or SSE

- **WHEN** an authorized image attempt returns one visible file and final usage
- **THEN** the Images translation receives one confirmed result, preserving bytes and final counters without a second debit
- **AND** a fragmented stream or a private thought image never supplies a preview

#### Scenario: A file cannot be published

- **WHEN** a response is truncated, blocked, malformed, contains multiple results, loses permission, fails settlement or reports an error after STOP
- **THEN** delivery fails once without any image bytes or automatic retry and the claim is released
- **AND** a completed provider charge with final usage survives a subsequent local raster validation failure

### Requirement: Gemini input images are verified and scoped

The internal Gemini adapter SHALL allow inline user images only for the selected enabled vision mapping. It SHALL preserve ordered text and image parts as native contents, keep verified PNG, JPEG and WebP bytes exact and convert GIF frame zero to PNG. It MUST bound decoding off the event loop, reject unsupported references locally and keep image data out of traces and errors.

#### Scenario: History and replacement

- **WHEN** a caller supplies a labeled image, replays that history and later appends another image
- **THEN** the first image is preserved on replay and the newer image appears in its own position in JSON and streaming requests
- **AND** replacing the image preceding a signed tool step invalidates that replay

#### Scenario: Unavailable capability or invalid media

- **WHEN** the vision mapping is missing, disabled or changed during preparation, or a file is malformed, remote or over budget
- **THEN** preparation refuses the request before provider contact and returns a safe validation error
- **AND** the next valid request can proceed

### Requirement: Gemini requests preserve normalized text and signed history

For native and v1 Responses the internal adapter SHALL prepare a bounded generateContent body with effective instructions, ordered user and model text and verified signed steps. JSON and SSE SHALL use the same body. The body MUST exclude client routing, credential and project metadata. Unrepresentable content and late instruction edits visible in normalized input MUST fail before transport.

#### Scenario: An ordinary answer precedes a signed step

- **WHEN** a caller supplies earlier user and assistant messages, a new question and a completed tool exchange
- **THEN** the native contents preserve the conversation and the exact signed parts and paired results in order
- **AND** changing the instructions or preceding text invalidates the signed exchange

#### Scenario: Controls and metadata

- **WHEN** a normalized request carries generation controls, client metadata and a cache routing key
- **THEN** supported controls are encoded in generationConfig and the client metadata and routing key stay local

### Requirement: Gemini function selection matches issued declarations

The adapter SHALL group functions in `tools[].functionDeclarations`, preserve ordered object schemas as `parametersJsonSchema` and enforce automatic, disabled, required and named selection on the new step. It MUST reject missing or duplicate names, undeclared selections, strict enforcement and malformed declarations before forwarding.

#### Scenario: Named selection on one step only

- **WHEN** a caller forces a declared function
- **THEN** only that name is allowed in ANY mode and a successful terminal without that call is rejected
- **AND** a later request can disable new calls while replaying the previously validated step

### Requirement: Gemini response projection has one authoritative outcome

For one Gemini candidate the adapter SHALL stream visible text in numbered events and use the same terminal for JSON, preserving the public model, item IDs and final usage. It MUST bound retained data and omit native diagnostics, signatures and thought text. Only STOP followed by clean EOF may produce `response.completed`. A text token limit SHALL produce `response.incomplete` with `max_output_tokens`.

#### Scenario: Text and a trailing usage snapshot

- **WHEN** a provider streams text, STOP and a usage-only trailer
- **THEN** the first text is available before EOF, the terminal and buffered result agree and the final counters replace earlier cumulative observations

#### Scenario: Provider error inside HTTP 200

- **WHEN** an error, a blocked candidate, a malformed response or a premature end occurs, including an error after STOP
- **THEN** one sanitized `response.failed` and the matching source failure are recorded, and buffered collection raises the equivalent forwarding error
- **AND** no later event can replace the failure with success

#### Scenario: Tool issuance requires successful termination

- **WHEN** the provider includes a function call
- **THEN** the adapter withholds actionable events until successful termination and exposes the same public items for scoped history and response delivery
- **AND** a failed or incomplete exchange makes no tool step available for commit

### Requirement: Gemini function steps preserve native parts and result ownership

The signed Gemini function adapter SHALL project only complete successful steps with a signature on the first function call. It MUST preserve the exact model parts, including ordering, opaque signatures and optional native call IDs. Client-facing items SHALL use distinct public call IDs and MUST NOT expose signatures or native IDs. Only a successful commit under the original scope may publish replay evidence. Evidence MUST be bounded by time, item count and bytes.

#### Scenario: Parallel results arrive in reverse order

- **WHEN** a caller echoes the issued calls and returns one text result per call in reverse order
- **THEN** the adapter restores the original model step followed by one user step with all function responses in call order, exact names and original IDs only where present

#### Scenario: Sequential steps

- **WHEN** a caller continues a second signed function step after the first result
- **THEN** both earlier steps keep their own signatures and results at their original positions

#### Scenario: Untrusted or incomplete replay

- **WHEN** a binding is missing, expired, evicted, from different access, account, grant, project, source, model or conversation, or the preceding contents or issued step have been modified
- **THEN** the adapter refuses the history locally before forwarding and discloses no provider state
- **AND** duplicate, orphan, incomplete, interleaved or unrepresentable calls and results are refused before forwarding

### Requirement: Gemini tool results preserve effective client text

Gemini replay SHALL accept a string or an explicit array of up to 4096 exact `input_text` parts per function result. It SHALL concatenate text in order without separators, including an empty array as empty text. The effective text SHALL participate in later history checks. Other shapes MUST fail locally without losing any part silently or weakening ownership, ordering or history limits.

#### Scenario: Equivalent result on a later turn

- **WHEN** a client returns parallel results as text parts in reverse call order and later echoes equivalent strings
- **THEN** native results keep the original call order, exact text and signatures, and both encodings give the same continuation
- **AND** changing the effective text invalidates the later signed step

#### Scenario: Unsupported part in a result

- **WHEN** a result is absent, malformed, contains media or extra fields, or exceeds the part or byte budget
- **THEN** the request fails before provider I/O or quota reservation and does not invalidate a valid prior step

### Requirement: Signed Gemini replay checks effective ordered functions

A Gemini function result SHALL remain replayable when only client wrapper defaults or member order change and the ordered native declarations are byte-identical. Modified effective declarations, including reordered schema members, MUST invalidate the signed prefix before upstream I/O. Tool choice on the next step SHALL remain independent.

#### Scenario: An equivalent client resubmits the same declaration

- **WHEN** a caller adds `strict: false` to the same declared function while returning a signed result
- **THEN** the original native model parts and paired result are forwarded in order
- **AND** changing a parameter type or the serialized order of its schema fields is refused locally

### Requirement: Gemini diagnostics recognize complete short appends

Within one explicit Gemini conversation, diagnostics SHALL record `overlap` when both histories fit in their windows and the entire previous history is the start of the new one under the same instructions. This rule MUST NOT accept a short partial match, infer a provider cache hit or change anonymous thread matching.

#### Scenario: An image question continues the conversation

- **WHEN** a caller supplies a single image message, appends an answer and a follow-up question, then appends another image
- **THEN** both full appends report `overlap` for JSON and SSE, with the original measured cache counts
- **AND** replacing the original image in a short transcript reports `reset` even when the remaining messages match

#### Scenario: Only a short tail matches

- **WHEN** fewer than four retained messages match the beginning of a longer window and either history is truncated or the match excludes earlier messages
- **THEN** that short match alone does not establish a continuation
- **AND** identical windows and longer verified sliding overlaps retain their existing interpretation

### Requirement: Gemini prefix observations distinguish history from schemas

Internal Gemini dispatch SHALL compare effective history and declarations within a bounded, expiring, scoped baseline. Only completed, settled and authorized attempts may advance it. Late completions MUST NOT overwrite newer evidence. Diagnostic events SHALL include only change categories and observed token counts, preserving unknown cache counts. They MUST NOT affect model input, routing, signed replay or accounting.

#### Scenario: A transcript grows, slides and is summarized

- **WHEN** a caller appends history, drops two leading messages with verified overlap and then replaces the transcript with a summary
- **THEN** the first two continuations record overlap and the summary records a reset
- **AND** the same explicit conversation remains in use

#### Scenario: Comparing the transmitted function declarations

- **WHEN** a caller repeats a declaration, reorders its schema fields, then changes a parameter type
- **THEN** the events distinguish unchanged, reordered and changed declarations and record the respective provider counters
- **AND** an intervening failure or cancellation does not replace the last successful comparison point

### Requirement: Gemini usage translation preserves optional cache counts

Gemini usage translation SHALL project a complete `usageMetadata` snapshot to Responses usage without adding cumulative events. It SHALL preserve an explicit in-range `cachedContentTokenCount` including zero and omit a missing or invalid one. Invalid required counts MUST NOT manufacture usable input or output. This translation MUST NOT activate a connector or infer a provider from a compatible model name.

#### Scenario: A later snapshot omits the counter

- **WHEN** a later complete Gemini usage snapshot omits the cache counter supplied earlier
- **THEN** the resulting Responses usage reports the later token totals with unknown cache usage

### Requirement: Grok log preserves measured cache usage

For native and v1 HTTP Responses, JSON and SSE, Grok logging SHALL store a valid explicit cached input count including zero with `cacheReported=true`. It SHALL store null cached input with `cacheReported=false` for absent or invalid counts, including counts exceeding input. Historical rows without provenance SHALL retain a null flag. Logging MUST NOT change settlement or substitute an estimate for a measurement.

#### Scenario: Explicit zero and omission

- **WHEN** a Grok completion reports zero cached tokens and another omits the counter
- **THEN** the request log exposes `cachedInputTokens` as zero and null respectively, with distinct presence flags

### Requirement: Grok request log records the selected route

Native and v1 HTTP Responses SHALL record the validated Grok attempt's local `providerAccountRef` and `routeReason` for JSON and SSE. Only principals with both conversation read and account write permissions may view or search these fields. They MUST NOT contain account keys, credentials, request data or session keys, appear in model responses, replace a Codex account ID or be inferred for older history.

#### Scenario: Preference and owner

- **WHEN** selection uses fair rotation, an available preference, a busy or unavailable preference's alternative, or a required owner
- **THEN** the actual account is identified with `rotation`, `preferred`, `preferred_busy`, `preferred_unavailable` or `owner` respectively
- **AND** a concurrent temporary alternative does not overwrite another attempt's attribution

#### Scenario: Failure boundary

- **WHEN** egress or the final grant check fails before opening the relay
- **THEN** neither field is populated
- **AND** a provider rejection after a validated selection retains the attempted reference and reason

### Requirement: Grok usage origin is distinct from token counts

A Grok dispatch SHALL set `usageOrigin` to `provider` for observed usage, `estimated` for successfully settled estimates and `unavailable` otherwise. It SHALL preserve the existing settlement rules and MUST NOT write estimated counts as observed usage. The dashboard SHALL distinguish these origins in request details and accept absent fields.

#### Scenario: Missing usage on a limited key

- **WHEN** a stream finishes without provider usage and settlement uses a successful estimate
- **THEN** the log identifies the estimate and leaves measured counts null
- **AND** a released attempt without observed counters reports unavailable usage

### Requirement: Grok request history distinguishes missing prices from zero

Grok JSON and SSE request logs SHALL use the public model's configured token rates and observed usage. Undetermined totals SHALL remain null in storage and in `costUsd` and `costBreakdown.totalUsd`. Known zero SHALL remain numeric zero. Reading history MUST NOT reprice Grok with current or OpenAI rates. The dashboard SHALL distinguish unknown, zero and sub-cent positive amounts. This distinction MUST NOT change key settlement.

#### Scenario: Missing and explicit zero rates

- **WHEN** a key uses an unpriced model and then uses it with explicit zero rates
- **THEN** the first amount remains unknown and the second is zero even after rates change
- **AND** legacy Grok zeroes without usage provenance appear as unknown

#### Scenario: Incomplete observations

- **WHEN** usage is absent, any consumed token category lacks a rate, or an unknown cache split affects the price
- **THEN** the recorded total is unknown
- **AND** an omitted cache rate inherits the input rate, allowing a total when the split does not affect cost

#### Scenario: Narrow request log columns

- **WHEN** a positive Grok amount below one millionth of a dollar appears in the default or a manually narrowed cost column
- **THEN** its full formatted value remains inside the column and the operator's saved width is respected

### Requirement: Cursor request history preserves source price availability

Cursor JSON and SSE attempts SHALL record a nullable USD total at the public mapping's dispatch rates. The request log SHALL return the stored amount in `costUsd` and `costBreakdown.totalUsd` without repricing. The dashboard SHALL distinguish unknown, calculated zero and sub-cent values in the row and details. Request valuation SHALL remain separate from client-key settlement.

#### Scenario: An operator adds prices after the request

- **WHEN** an unpriced request is followed by requests at explicit zero and positive rates, then the source is edited or removed
- **THEN** the first amount remains null, the second is zero and the third keeps the original unrounded value
- **AND** legacy zeros without usage provenance and estimates without measured usage appear as unknown

#### Scenario: Cache reporting is missing

- **WHEN** nonzero input has different ordinary and cached rates and the cached count is missing or invalid
- **THEN** the total is unknown; a reported zero instead uses the ordinary input rate
- **AND** an omitted cache rate inherits the input rate and a missing rate for a consumed category leaves the total unknown

#### Scenario: The output count is missing

- **WHEN** a terminal update supplies only the input count and no output delta was received
- **THEN** the log leaves the output measurement and cost unknown; an explicit zero count or a reported delta instead supports valuation
- **AND** the wire response and reservation keep their existing fallback behavior

#### Scenario: An operator opens the request log

- **WHEN** an operator inspects an unknown price, a known zero or a positive amount below one millionth of a dollar
- **THEN** the row and details show `—`, `$0.00` or `<$0.000001` respectively and the details distinguish a catalog estimate from a provider charge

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

### Requirement: Cursor enrollment supplies conservative managed mappings

On first verified enrollment without an existing Cursor source or prior binding, the service SHALL create a Responses-only managed source without a source key. It SHALL add missing `cursor/<id>` mappings to its enabled managed source, respecting operator aliases, conflicts, disabled entries and pricing. Enrollment SHALL NOT grant client permissions, adopt manual sources or recreate a deleted managed source.

#### Scenario: An operator owns the configuration

- **WHEN** an operator renames or disables a mapping, disables the source, or deletes the managed source before reconnecting
- **THEN** enrollment preserves that choice and access remains subject to enabled mappings and explicit assignment

### Requirement: Cursor clients and dispatch use observed upstream IDs

Cursor client listing, retrieval and HTTP execution SHALL require an enabled mapping whose exact upstream ID was observed on an eligible account's current grant. Dispatch SHALL verify the selected grant and model again before contacting Cursor. Account restrictions and owner pins SHALL narrow the candidates. Operator configuration SHALL remain accessible independently of eligibility.

#### Scenario: Owners have disjoint inventories

- **WHEN** two owners each report a different model and a client requests one on either HTTP Responses route
- **THEN** only an eligible owner of that model can serve it and request attribution uses an opaque reference

#### Scenario: The final eligible owner is lost

- **WHEN** the last matching grant is paused, expired, deleted or replaced with one lacking that model
- **THEN** new client discovery omits it and execution cannot start a run with that owner or fall back to another provider

### Requirement: Gemini Web text advances only confirmed conversations

The internal Gemini Web text exchange SHALL belong to a single profile generation, client access scope, model and session. It MUST accept only an initial user text or an exact continuation of its confirmed user and assistant history. It SHALL release an owned source on every exit and bound read time, retained data and snapshot count. It MUST require current access before opening and before publishing success. It MUST NOT activate a provider, infer token usage or require a Gemini API project.

#### Scenario: Repeated visible snapshots

- **WHEN** a single reply repeats decoded text and later appends more characters
- **THEN** the numbered Responses stream emits each addition once, and the final text, public model and message identity agree with the buffered result
- **AND** only an explicit final snapshot followed by clean exhaustion, source cleanup and successful authorization can advance the conversation

#### Scenario: A turn is interrupted

- **WHEN** the provider rewrites a visible prefix, exceeds bounds, loses access, ends early or fails during delivery or cleanup
- **THEN** a connected consumer receives one sanitized failure, with no automatic retry or change to the last confirmed continuation
- **AND** early consumer exit or cancellation releases the source and preserves that continuation

#### Scenario: A client continues an existing conversation

- **WHEN** a client supplies the full confirmed history followed by one new user text in the same scope
- **THEN** the source receives only the new text and the last confirmed private identifiers
- **AND** a concurrent turn, changed scope, unsupported content or a modified history is refused before a second source opens

### Requirement: Gemini Web driver replies remain bound to one authorized text turn

A prepared web client SHALL serve a text turn only while the owning scope remains authorized and the exact requested upstream identifier is uniquely available. Each turn SHALL start a fresh chat at the prior confirmed position and release its reply stream on every exit. The adapter MUST keep driver diagnostics, thoughts, raw deltas, private identifiers and provider media out of Responses.

#### Scenario: An exact model returns cumulative text

- **WHEN** an available model returns one visible candidate with a finished status and matching final chat position
- **THEN** the exchange uses the decoded cumulative text and confirms the identifiers only after the driver stream has closed and delivery has succeeded
- **AND** the next turn sends only the new question with the confirmed position, even if the old chat is mutated later

#### Scenario: The client or reply is unsuitable

- **WHEN** the account is unavailable or the model is missing, ambiguous, disabled or resolves to a different identifier
- **THEN** the adapter refuses the turn before sending a question
- **AND** an ambiguous candidate, nontext output, unfinished reply, changed final position, access loss or stream failure prevents confirmation and produces a sanitized failure for a connected caller

#### Scenario: The consumer disconnects

- **WHEN** delivery is interrupted with a driver stream still open
- **THEN** the exchange releases the stream before accepting a new turn, retains the previous confirmed position and leaves the caller-owned client available to its owner

### Requirement: Gemini Web delivers a single confirmed generated image

The internal web image exchange SHALL require current authorization for the selected profile, exact model and requested operation. It SHALL use a fresh chat and a single prompt, with one validated original for an edit. It MUST bound reads, close the source and verify final candidate and image ownership before requesting media. It MUST NOT expose search results, previews, private identifiers, driver errors or inferred usage.

#### Scenario: An image is generated or edited

- **WHEN** one generated image belongs to the confirmed final reply and the bounded media read, raster validation, settlement and access checks succeed
- **THEN** JSON and streamed Images delivery preserve the original result bytes and report the detected PNG, JPEG or WebP format
- **AND** streaming emits one operation-specific completion followed by one terminator

#### Scenario: The final result cannot be confirmed

- **WHEN** the original is invalid, an edit returns the original bytes, ownership changes, output is ambiguous or incomplete, a deadline expires, the raster is corrupt, access is revoked or settlement fails
- **THEN** the caller receives a sanitized failure before image delivery, without automatic replay
- **AND** cancellation releases the owned stream while the prepared client remains under its owner's control

### Requirement: Gemini Web media reads stay with the approved session

When no explicit media reader is supplied, Gemini Web image delivery SHALL require a compatible prepared streaming transport before generation and use only that same authorized transport for the confirmed image. It MUST verify HTTPS, disable automatic retries and redirects, bound response buffering and close each transfer without closing the session. A failed transfer MUST NOT expose media locations, response bodies or transport diagnostics to the consumer.

#### Scenario: An approved turn returns a complete image

- **WHEN** a confirmed generated image points to an HTTPS resource on `lh3.googleusercontent.com`
- **THEN** the built-in reader SHALL check access before each GET and follow at most five distinct same-origin text pointers of at most 8192 bytes each
- **AND** it SHALL pass only a complete, bounded binary result through the existing raster, settlement and delivery checks

#### Scenario: A location or transfer is invalid

- **WHEN** a resource redirects, points outside the approved origin, repeats a location, exceeds a limit, returns ambiguous framing or fails before clean completion
- **THEN** the reader MUST reject the exchange without following an unsafe location, retrying generation, settling success or emitting image data

#### Scenario: An in-progress download loses authorization or is cancelled

- **WHEN** access or session ownership changes before the next request or delivery, or the consumer cancels a download
- **THEN** the exchange MUST release its active transfer, withhold the image and make no further media request

### Requirement: Managed Gemini Web turns share one profile owner

A worker's Gemini Web session registry SHALL accept a dedicated prepared client only for a matching imported profile and a finite grant. It MUST reserve the profile exclusively across text and image delivery until the entire turn releases its streams, and verify current access to the requested operation. The local inventory alone MUST NOT authorize service.

#### Scenario: Another turn arrives while a profile is in use

- **WHEN** a managed text or image turn holds a profile
- **THEN** a concurrent turn on that profile SHALL fail as busy before starting another chat
- **AND** other profiles SHALL remain independent and confirmed text history SHALL be isolated by the full caller scope

#### Scenario: An identity, permission or transport changes

- **WHEN** the local organization or address no longer matches at admission, or a delivery check encounters a stale generation, changed transport, expired grant or revoked access
- **THEN** the registry MUST refuse further use under that authorization without replaying the turn, publishing a new success or disclosing private identifiers

#### Scenario: A client retires

- **WHEN** a generation is retired, an expired session is swept or the registry shuts down
- **THEN** new work on the affected binding MUST stop immediately and the owned client SHALL close once after any active turn releases its streams
- **AND** competing cleanup calls SHALL share the close result, including a bounded close failure, and a delayed retirement of an old generation MUST NOT close its replacement

### Requirement: Managed Gemini Web sessions require a current client-bound identity grant

The worker SHALL obtain the verified identity and expiry from its configured session authority independently of the caller selecting a profile. It MUST bind the exact client and transport to one organization, profile, stable subject, normalized verified address and finite expiry. A profile selection MUST NOT supply or extend its own evidence.

#### Scenario: An authorized client is handed off

- **WHEN** a current grant identifies the selected imported profile, the exact prepared client and its transport
- **THEN** the worker SHALL accept the client for the issuer's lifetime and still require authorization for individual operations
- **AND** for that registry's lifetime the same subject MUST NOT move to another profile or be silently replaced on reconnect

#### Scenario: A grant cannot establish ownership

- **WHEN** evidence is absent, unverified, invalid, expired or names a different client, transport, organization, number or address
- **THEN** the handoff MUST fail before the registry takes ownership, starts a chat or discloses identity data

#### Scenario: Evidence is replaced or withdrawn

- **WHEN** an admission, delivery or cleanup check observes a missing or replaced grant
- **THEN** that generation MUST remain unusable even if the old evidence reappears, and the next cleanup sweep SHALL retire it
- **AND** the worker MUST withhold further successful output and require a new handoff for a renewed grant

#### Scenario: A failed turn loses its sign-in grant

- **WHEN** an operation authorization returns or raises, and again when a text or image turn releases its profile on any exit
- **THEN** the worker SHALL check the local grant before the next delivery or reuse and permanently invalidate that generation if confirmation is lost
- **AND** release SHALL preserve the turn's outcome, including cancellation, and allow cleanup to close the client once

#### Scenario: Only the operation is denied

- **WHEN** a turn is refused while the same sign-in grant remains valid
- **THEN** the profile SHALL remain usable for a later authorized turn without a new sign-in

### Requirement: The application owns the optional Gemini Web registry

When configured with a trusted Gemini Web policy, the application SHALL create one registry per worker lifespan, check admission against process drain and periodically release expired or revoked sessions without overlapping sweeps. Without a policy it MUST NOT start this work. Supplying the policy MUST NOT expose new routes or initiate sign-in.

#### Scenario: An enabled worker runs and restarts

- **WHEN** a configured worker enters its lifespan and receives an authorized client for an imported profile
- **THEN** the registry SHALL serve the existing internal exchanges and reclaim idle withdrawn grants even without another request
- **AND** a later lifespan SHALL use a new registry without inheriting the old generation

#### Scenario: Drain starts during admission or a sweep

- **WHEN** drain begins while a handoff, turn or sweep is active
- **THEN** the worker MUST refuse new work and refuse transfer of a client still awaiting admission
- **AND** shutdown SHALL account for pending handoffs and release each owned client once after the associated turn has released its streams

#### Scenario: Cleanup stalls or fails

- **WHEN** registry teardown exceeds the remaining drain allowance or a client cannot close
- **THEN** the application SHALL report the incomplete cleanup without private details, withhold the clean shutdown marker and continue teardown of other services
- **AND** unfinished work SHALL remain tracked within the existing process exit deadline
