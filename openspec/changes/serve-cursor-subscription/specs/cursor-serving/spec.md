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

### Requirement: Cursor subscription model-source serving

Metis SHALL serve public `cursor/<slug>` models through enabled, assigned `cursor_subscription` model sources on the Responses routes, in streaming form and as a synthesized non-streaming completion, substituting the source's `upstream_model` mapping into the wire payload only. Cursor credentials SHALL live in provider accounts, never in the source row, and a source that lost its mapping SHALL fail closed before any account is used.

#### Scenario: Streaming response over the real route

- **GIVEN** an enabled, assigned `cursor_subscription` source with an `upstream_model` mapping and an ACTIVE Cursor provider account
- **WHEN** a streaming Responses request names the public `cursor/<slug>` id
- **THEN** the upstream model id is substituted on the wire only, the answer relays as canonical Responses SSE frames carrying the public model in policy and settlement, and the request-log row attributes the Cursor transport

#### Scenario: Non-streaming completion is served

- **GIVEN** the same source and account
- **WHEN** a non-streaming Responses request names the public id
- **THEN** the same pipeline aggregates the projected stream into one complete Responses object with usage and answers HTTP 200 JSON

#### Scenario: Lost mapping fails closed

- **WHEN** the selected source model no longer carries a usable `upstream_model`
- **THEN** the dispatch fails with a fixed error before any account is acquired or contacted

### Requirement: Cursor credential refresh discipline

On an upstream credential rejection, when the lease carries the durable refresh credential preserved at onboarding, Metis SHALL exchange it exactly once through the documented exchange and retry the run exactly once. The first rejection SHALL settle the lease release-equivalently; an exchange failure or a second rejection SHALL move the account to reauthentication through the pool's conditional transition.

#### Scenario: Expired access token exchanges once and serves

- **GIVEN** an account whose stored access token is rejected upstream and whose refresh credential is the durable user API key
- **WHEN** the first run attempt is rejected as unauthenticated
- **THEN** exactly one exchange runs with the durable credential, the retry uses the minted token, the account stays ACTIVE, and the client receives the completed answer

#### Scenario: Rejected durable key moves the account to reauthentication

- **WHEN** the exchange fails or the retried run is rejected again
- **THEN** the client receives a fixed credential-free error (never 401/403), the account transitions ACTIVE to REAUTH_REQUIRED, and no further exchange or retry runs for that request

### Requirement: No fabricated Cursor credential persistence

Because the Cursor exchange yields no upstream expiry fact, Metis SHALL NOT persist the minted token as a rotation with a fabricated expiry; the minted token SHALL stay in memory for the one request, and the stored credentials SHALL change only through re-onboarding.

#### Scenario: Minted token is not written to the store

- **GIVEN** a serving request that refreshed through the exchange
- **WHEN** the request completes
- **THEN** the provider account store still holds the previously persisted credentials and the minted token exists only in that request's memory

### Requirement: Cursor capability guards before selection

Cursor-owned models SHALL NEVER reach subscription accounts. Unsupported request shapes -- tools, tool choices, system prompts, remote conversation references, structured multi-turn or tool-bearing history, continuity anchors, uploaded file references and remote compaction -- SHALL be refused with typed errors before any account selection.

#### Scenario: Unsupported payload is refused before selection

- **GIVEN** a Cursor-owned model and a request carrying tools, a tool choice, a system prompt or structured multi-turn input
- **WHEN** the request reaches the route
- **THEN** it is answered with a typed client error before any provider account is acquired and before the transport dispatches

### Requirement: Cursor source ownership isolation

Unknown, disabled or unassigned Cursor-owned models SHALL answer 404, 503 or 403 respectively, and the WebSocket transport SHALL bounce `cursor/<slug>` candidates to the HTTP transport, where the specific denial answers. ACTIVE accounts of other providers SHALL never be leased, dispatched or health-affected for a Cursor-owned request.

#### Scenario: Other providers stay isolated

- **GIVEN** ACTIVE provider accounts of other providers and no ACTIVE Cursor account
- **WHEN** a Cursor-owned model is requested
- **THEN** the empty Cursor pool answers its fixed 503 and no foreign account is ever leased, dispatched or health-affected

#### Scenario: WebSocket transport bounces Cursor-owned ids

- **WHEN** the WebSocket ownership lookup resolves a `cursor/<slug>` model -- known, unknown or disabled
- **THEN** the model answers source-owned and the request is served, or specifically refused, on the HTTP transport

### Requirement: Cursor serving health settlement

The serving opener SHALL settle the leased account's health exactly once per request, keyed on the upstream outcome: a success terminal credits the account, an upstream rate limit cools it down with the pool's bounded backoff, transport, deadline, truncation and protocol failures cool it as transient, an interactive capability refusal and the request-shape refusals settle as plain releases, and a client departure at any point never demotes the account.

#### Scenario: Client departure never demotes the account

- **GIVEN** a streamed Cursor run the client stops reading or cancels
- **WHEN** the stream teardown completes
- **THEN** the lease settles release-equivalently exactly once and the account's health is unchanged

### Requirement: Cursor source configuration in the dashboard

The dashboard SHALL let an operator create and edit `cursor_subscription` sources: the kind selectable alongside the existing kinds, model rows entered as `cursor/<public-id>=<upstream-model-id>` mapping lines, no source API key field, the base URL editable with the pinned Cursor API host as the default, and route capabilities locked to Responses while streaming stays operator-editable. New operator-facing strings SHALL be localized like the existing model-source strings.

#### Scenario: Operator creates a Cursor subscription source

- **GIVEN** the model-sources settings and the Cursor kind selected
- **WHEN** the operator submits mapping lines without an API key
- **THEN** the created source carries the public `cursor/<slug>` rows with their `upstream_model` metadata, the typed base URL, and no source API key

#### Scenario: Operator edits an existing Cursor source

- **GIVEN** a stored `cursor_subscription` source
- **WHEN** the operator re-points a mapping at another upstream model and saves
- **THEN** the updated rows carry the new `upstream_model` metadata, other raw metadata keys survive, and the streaming flag follows the operator toggle

### Requirement: Cursor source models in the catalog

Enabled, assigned `cursor_subscription` source models SHALL appear in the operator-visible catalog routes (`/v1/models` and the Codex models listing) beside the OpenAI-compatible source models, and an API key without source scope SHALL select and serve a reserved `cursor/<slug>` model instead of skipping it in favor of the subscription registry. The Grok kind's catalog presence SHALL stay unchanged.

#### Scenario: Cursor model is listed and served without source scope

- **GIVEN** an enabled `cursor_subscription` source and an API key without source assignments
- **WHEN** the key lists models and requests the public `cursor/<slug>` id
- **THEN** the model appears in both catalog listings and the Responses request is served by the Cursor source
