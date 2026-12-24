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

### Credential-safe terminal behavior

No upstream text, SQL parameters, access tokens, conversation bodies, tool arguments or tool results enter protocol errors or logs. Every read and decompression has a byte bound; every continuation checks its generation so late events from an older run cannot mutate a newer turn.

## Verification

- Byte-by-byte and coalesced Connect frames, gzip, oversized input, malformed terminal JSON and post-terminal input.
- Later local TLS/HTTP/2 integration for bidirectional writes, cancellation and proxy routing.
- Later structured history, tool round-trip, Responses and Codex regression checks.
