## ADDED Requirements

### Requirement: Connect frames are bounded and decoded incrementally

The Cursor Agent v1 codec SHALL use a one-byte flags field, a four-byte big-endian payload length and a maximum 16 MiB payload. It SHALL accept arbitrary input fragmentation and multiple frames per input chunk, reject reserved flags and oversized lengths before allocating the declared payload, and reject input after EndStream. Gzip payloads SHALL also be limited to 16 MiB after decompression.

#### Scenario: Fragmented and coalesced frames preserve payloads

- **WHEN** one frame arrives byte by byte or several frames arrive in one chunk
- **THEN** the decoder returns each complete payload once with its flags

#### Scenario: Oversized or compressed-expanding input fails closed

- **WHEN** a declared payload or its decompressed form exceeds 16 MiB
- **THEN** the codec rejects it without allocating the declared payload

### Requirement: Native bidirectional streams preserve command ownership

Native `http2_bidi_v1` SHALL keep upload open after the initial body, support Send/Finish with per-command acknowledgements, use bounded queues, and deliver response chunks independently. A helper without it SHALL refuse only the new operation. Normal cancellation SHALL wait for acknowledgement; failure SHALL use bounded cleanup and stop the helper generation if cancel cannot be dispatched.

#### Scenario: Initial body does not close the upload

- **WHEN** a bidirectional request opens with a body
- **THEN** the upload remains open for subsequent Send commands and closes only on Finish or cancellation

#### Scenario: Cancel reaches the upstream before local cleanup

- **WHEN** the caller closes an active bidirectional stream
- **THEN** the helper receives cancel and resets the upstream stream before Python unregisters its request

#### Scenario: Unacknowledged cancel has bounded cleanup

- **WHEN** cancel dispatch or its acknowledgement times out
- **THEN** the client makes one best-effort cancel, terminates the local pump, unregisters the request and reports an error instead of waiting indefinitely
- **AND** if cancel cannot be dispatched after the fallback attempt, the helper generation is stopped so the upstream Run cannot remain active without an owner

### Requirement: Agent endpoint discovery stays inside the egress policy

Before opening AgentService/Run, the client SHALL POST an empty JSON object to ServerConfigService/GetServerConfig through the resolved route or explicitly allowed direct egress. It SHALL prefer `agentnUrl`, then `agentUrl`, and accept only an HTTPS root URL on `cursor.sh` or its subdomain. The Run request SHALL reuse the same route, native `http2_bidi_v1` transport and credential-safe failure mapping.

#### Scenario: Discovered Agent URL is validated before dispatch

- **WHEN** server config returns a valid `agentnUrl` and another `agentUrl`
- **THEN** `agentnUrl` is normalized and selected for AgentService/Run over the same route

#### Scenario: Untrusted Agent URL is refused before dispatch

- **WHEN** server config returns an HTTP, non-Cursor, userinfo-bearing or path-bearing URL
- **THEN** discovery fails as `invalid_response` and no Run stream is opened

### Requirement: Protobuf run requests preserve conversation and tool contracts

The Cursor Agent v1 wire codec SHALL encode model, conversation ID, user or resume action, checkpoint or SHA-256-addressed JSON history blobs, system instructions, MCP JSON Schemas, KV replies and MCP text/image results. It SHALL reject invalid JSON and oversized payloads without network I/O. Decoding SHALL be bounded and preserve repeated fields.

#### Scenario: History is hashed and deduplicated

- **WHEN** a run contains repeated JSON history messages
- **THEN** conversation state carries each SHA-256 root in order and the blob store contains one copy per distinct message

#### Scenario: Instructions and tool results keep their wire shape

- **WHEN** a request carries instructions, an MCP schema and a text/image result
- **THEN** the encoded context and result preserve the schema, text, image bytes and MIME type

### Requirement: Cursor conversations have one verified owner

A Cursor conversation SHALL be bound to the verified API-key scope, source, public and upstream models, and `ServingOwner`. Continuation SHALL require the same opaque handle, access hash and generation. Pending tool calls SHALL be accepted once per call ID and rejected on duplicates, foreign IDs or late generations. Entries SHALL have bounded capacity and TTL.

#### Scenario: Three turns retain one upstream conversation

- **WHEN** an owner starts, finishes and continues two more turns
- **THEN** the upstream UUID is retained while the local generation advances

#### Scenario: Foreign or late continuations fail closed

- **WHEN** another API-key scope or an older generation supplies a continuation or tool result
- **THEN** it is rejected before a new Run or tool execution

### Requirement: Caller tool dispatch is unique and bounded

The runner SHALL validate the conversation generation before dispatch and while consuming every frame. Only `ExecServerMessage.mcp_args` SHALL create caller function calls; transcript notifications SHALL NOT execute them. Calls SHALL be registered before publication and published at most once. Pending calls, queued results, stored blobs and exec identifiers SHALL be bounded. Exec identifiers SHALL NOT exceed 1024 UTF-8 bytes.

#### Scenario: Duplicate or foreign calls do not execute twice

- **WHEN** the upstream repeats a call ID or a client supplies an unknown, duplicated or stale result ID
- **THEN** the runner rejects it before another function-call publication or tool execution

### Requirement: Tool results and cancellation preserve generation ownership

Tool results SHALL be accepted only for pending calls in the same active generation. Duplicate, foreign, early and late results SHALL be rejected without execution or upstream reply. Accepted results SHALL be consumed once and returned with the original call ID, numeric exec ID and exec UUID. Heartbeats SHALL continue during caller execution. Cancellation SHALL invalidate late events and use bounded cleanup.

#### Scenario: Cancellation invalidates late events and results

- **WHEN** a run is cancelled and its conversation generation advances
- **THEN** late checkpoints, calls, usage, terminal events and results from the old run cannot mutate or continue the new turn
- **AND** stream cleanup remains bounded

#### Scenario: Parked calls still reject partial terminal frames

- **WHEN** a run parked after a function call reaches EOF with a partial terminal frame
- **THEN** no invocation is published and the run fails instead of reporting success

### Requirement: Agent events project to bounded Responses streams

The Cursor adapter SHALL emit a created response, ordered output-item lifecycles and a completed response with the public model and observed usage. Function calls SHALL preserve their call ID, name and JSON arguments. Internal tool-result acknowledgements SHALL NOT create another invocation. Retained output SHALL be bounded, and every emitted frame SHALL update stream observations.

#### Scenario: Function calls and text form one valid Responses terminal

- **WHEN** Cursor emits a function call, accepts its result and then emits text
- **THEN** the stream contains one complete invocation with the original call ID and a completed response containing both output items

### Requirement: Responses input becomes stateless structured history

Cursor serving SHALL convert supported Responses messages, assistant calls and tool outputs into bounded structured history. A final user message SHALL become the new Run action. If the last item is a function result, the user request SHALL stay in history before its call and result. Function results SHALL retain call IDs, tool names, text and supported image content. Unsupported continuity, media or tool-choice modes SHALL be rejected before account acquisition.

#### Scenario: A tool result is visible to the next answer

- **WHEN** Responses input ends with a user turn, an assistant call and that call's unique result
- **THEN** history contains those three items in order and the action continues from the result without repeating the user request

### Requirement: Cursor source routing is isolated and attributable

A `cursor_subscription` source SHALL use Responses-only capabilities and a mandatory upstream model mapping. Its public models SHALL use the `cursor/<slug>` namespace and SHALL NOT enter Codex or OpenAI-compatible selection. Request logs SHALL record `cursor_agent_v1_h2` transport and the selected source's policy scope. Source assignment, model allowlists and account restrictions SHALL be enforced before upstream dispatch.

#### Scenario: Reserved Cursor model bypasses subscription accounts

- **WHEN** an API key requests a configured `cursor/<slug>` model
- **THEN** only its Cursor source can serve it and the request log carries Cursor transport attribution

### Requirement: Stream completion is explicit and credential-safe

A complete Cursor Agent v1 stream SHALL contain EndStream and no partial trailing frame. Terminal JSON errors SHALL expose only an allowlisted protocol code and a fixed public message; upstream text SHALL be discarded.

#### Scenario: Terminal error does not echo upstream text

- **WHEN** EndStream carries an allowlisted error code and text containing a credential
- **THEN** the error exposes the code and fixed message without that text

#### Scenario: Truncated or post-terminal input is rejected

- **WHEN** the stream finishes without EndStream, has a partial frame, or carries bytes after EndStream
- **THEN** the codec raises a fixed protocol error
