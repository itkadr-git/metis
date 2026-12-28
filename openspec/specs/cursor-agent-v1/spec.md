## Purpose

Define the isolated Cursor Agent v1 Connect contract used by subscription serving.

## Requirements

### Requirement: Connect frames are bounded and decoded incrementally

The Cursor Agent v1 codec SHALL use a one-byte flags field, a four-byte big-endian payload length and a maximum 16 MiB payload. It SHALL accept arbitrary input fragmentation and multiple frames per input chunk, reject reserved flags and lengths above the cap, and reject input after EndStream. Gzip payloads SHALL also be limited to 16 MiB after decompression.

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

### Requirement: Cursor HTTP requests open with one owned Run

The Cursor HTTP adapter SHALL validate ownership, frame the Run and supply it as the initial bidirectional request body before waiting for response headers. The receiver SHALL retain that generation for follow-up writes and SHALL NOT send another Run on that stream.

#### Scenario: The peer reads Run before replying

- **WHEN** a Cursor peer waits for the full initial Connect frame before sending HTTP/2 response headers
- **THEN** the peer receives one Run containing the current model, conversation and action
- **AND** the client can answer a context request on that stream and deliver the completed response with its usage

#### Scenario: Headers arrive immediately

- **WHEN** the peer replies to the opening headers before processing the upload
- **THEN** the stream SHALL still carry exactly one Run followed by the required protocol replies

#### Scenario: The selected grant changes during endpoint discovery

- **WHEN** the selected account loses its model grant or the turn loses its claim during server discovery
- **THEN** the adapter SHALL refuse the attempt before handing the Run body to the native transport

#### Scenario: Opening fails or is cancelled

- **WHEN** an owned open is refused or cancelled before a stream is handed off
- **THEN** the service SHALL clean up the attempt and its claim without replaying the Run or releasing another generation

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

### Requirement: Stream completion is explicit and credential-safe

A complete Cursor Agent v1 stream SHALL contain EndStream and no partial trailing frame. Terminal JSON errors SHALL expose only an allowlisted protocol code and a fixed public message; upstream text SHALL be discarded.

#### Scenario: Terminal error does not echo upstream text

- **WHEN** EndStream carries an allowlisted error code and text containing a credential
- **THEN** the error exposes the code and fixed message without that text

#### Scenario: Truncated or post-terminal input is rejected

- **WHEN** the stream finishes without EndStream, has a partial frame, or carries bytes after EndStream
- **THEN** the codec raises a fixed protocol error

### Requirement: Cursor HTTP tool continuations preserve the caller transcript

Both HTTP Responses routes SHALL build a new Cursor Run from the supplied history and preserve instructions, declared function schemas, call IDs, names, arguments and results. A terminal `function_call_output` SHALL keep the originating user turn in its original position and use a fixed continuation action. A new trailing user message SHALL be the action exactly once. Invalid result associations SHALL fail before reservation and dispatch.

#### Scenario: The caller returns only the result after a tool call

- **WHEN** a caller supplies the prior conversation, a user request, the returned function call and its matching output as the last item
- **THEN** the Run history contains the request, call and result in that order and the action asks to continue using the results without replaying the request

#### Scenario: Two keys use the same prompt and call ID

- **WHEN** two assigned keys supply the same prompt and call ID with distinct results and optional follow-up text
- **THEN** each Run receives only its own transcript and any trailing user text is its sole action
- **AND** usage and logs are attributed separately to each key

#### Scenario: An output is missing, unmatched or repeated

- **WHEN** the supplied calls and outputs do not match one to one by call ID in the transcript
- **THEN** the HTTP route returns a client error without reserving quota or opening a Run

### Requirement: Cursor HTTP cancellation releases the active turn

A disconnected Cursor HTTP request SHALL release its active ownership and source capacity, settle the reservation once and record a cancellation. A later request SHALL be independent of late frames from the cancelled Run.

#### Scenario: The caller disconnects during opening or after text

- **WHEN** the client disconnects while opening the upstream stream or after receiving the first delta
- **THEN** the pending open is cancelled or the active stream closes, and another request can use that account
- **AND** late events cannot complete the cancelled response or change its settlement
