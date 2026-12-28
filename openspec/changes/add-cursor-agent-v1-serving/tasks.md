## 1. Connect codec

- [x] 1.1 Add bounded five-byte Connect framing, incremental decoding, gzip and terminal parsing with credential-safe errors.
- [x] 1.2 Add unit tests for fragmentation, coalescing, limits, compressed payloads, terminal errors and post-terminal input.
- [x] 1.3 Preserve upstream MIT notices and record the exact adapted revision.

## 2. Bidirectional native transport

- [x] 2.1 Add a versioned `http2_bidi_v1` native capability and bounded send/receive/cancel lifecycle.
- [x] 2.2 Resolve Cursor server configuration through the existing egress policy and open AgentService/Run over the same route.
- [x] 2.3 Verify local TLS/ALPN, proxy, backpressure, cancellation and old-helper refusal.

## 3. Conversation and tools

- [x] 3.1 Add the limited protobuf wire codec, instructions and structured history blobs.
- [x] 3.2 Bind conversations and pending calls to API-key scope, source, model and provider owner.
- [x] 3.3 Handle function calls/results, duplicate or foreign IDs, late events and cancellation.

## 4. Serving and acceptance

- [x] 4.1 Connect Cursor model sources to Responses streaming without entering Codex selection.
- [x] 4.2 Update release scope, catalog, key policy and request-log attribution.
- [x] 4.3 Run offline regressions, packaging and native checks on the isolated candidate before the approved production rollout. The packaged SDK and four loopback TLS/HTTP2 cases passed with one Run, one context reply and one settlement per request.
- [ ] 4.4 After the approved rollout, verify live Cursor with the owner's production connection, including tool round-trip, cancellation and usage reconciliation before release.
