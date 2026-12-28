## Context

The adapted Agent v1 contract comes from `enderzcx/cursor-agent2api` revision `50b6a160fbc7bdb94330c3fc2b85292e9bd87616` (MIT). It uses five-byte Connect envelopes over a bidirectional HTTP/2 `agent.v1.AgentService/Run` stream. This is distinct from Cursor Cloud Agents JSON/SSE and from Codex Responses.

## Decisions

### Bounded Connect codec first

A frame has one flags byte, a four-byte big-endian payload length and at most 16 MiB of payload. The incremental decoder accepts arbitrary chunk boundaries and multiple frames per chunk, rejects reserved flags and lengths above the cap, and stops after EndStream. Compressed payloads use gzip with a separately enforced 16 MiB decompressed cap; trailing or truncated compressed data is invalid.

EndStream errors use only an allowlisted protocol code and a fixed public message. Upstream error text is discarded because it can echo credentials or conversation content. A clean stream requires both EndStream and no buffered partial frame.

### Native HTTP/2 transport follows the codec

The next transport task extends the existing Rust native egress capability for bidirectional HTTP/2. No Go service, Python `h2` runtime promotion, protobuf package or Connect SDK is introduced. Python owns Connect and the limited protobuf wire codec; Rust owns socket, TLS, proxy and stream lifecycle.

### Full history before parked resumable runs

Initial serving uses a new Run for each client turn and SHA-256-addressed structured history blobs. This releases the account while a client tool runs and avoids inventing checkpoint recovery before ownership and cancellation are proven. Tool calls and results keep their public call IDs and remain scoped to the verified API key, source, model and provider account.

### Runner owns execution, replies and generation lifetime

For HTTP, the runner inherits the claim and stream from the [initial Run](../../specs/cursor-agent-v1/context.md). On a standalone empty stream the runner sends the Run itself. It sends heartbeats every five seconds, responds to request-context and KV operations, and maintains a bounded blob store. Only exec MCP arguments create caller work; transcript notifications are informational. A call is registered in the ownership index before its event becomes visible. Results are accepted only for a locally pending call that has not already been queued, then consumed through the same generation-checked index immediately before the MCP reply is encoded.

Every inbound frame rechecks the active generation. Cancellation closes the stream through its bounded native cleanup and aborts the local active turn, so an old runner cannot finish or mutate a continued conversation. Successful completion requires turnEnded, EndStream and no pending calls.

### Responses projection is independent from account serving

A worker-local projector converts runner events into standard Responses frames before account selection is connected. It owns response IDs, sequence numbers and bounded terminal output items, while the existing source usage parser observes every emitted frame. Function calls open and close exactly once with their public call ID. Tool-result acknowledgements remain internal and never become a second invocation. The same terminal payload supports streamed and collected Responses delivery.

### Credential-safe terminal behavior

No upstream text, SQL parameters, access tokens, conversation bodies, tool arguments or tool results enter protocol errors or logs. Every read and decompression has a byte bound; every continuation checks its generation so late events from an older run cannot mutate a newer turn.

## Verification

- Byte-by-byte and coalesced Connect frames, gzip, oversized input, malformed terminal JSON and post-terminal input.
- Later local TLS/HTTP/2 integration for bidirectional writes, cancellation and proxy routing.
- Later structured history, tool round-trip, Responses and Codex regression checks.
