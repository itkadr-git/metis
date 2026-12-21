## Context

The reference `cursor-agent2api` implementation uses `agent.v1.AgentService/Run` over HTTP/2 with Connect binary frames and a pinned protobuf schema. Metis already ships a native Rust egress helper capable of negotiating HTTP/2. The Python aiohttp transport cannot be used because it has no HTTP/2 support.

## Decisions

1. Pin request and response field numbers to the reviewed reference schema and golden bytes; do not infer protocol fields from samples.
2. Use the existing native egress client and enforce the reported HTTP/2 response version.
3. Keep access tokens out of logs and error payloads, including the derived Cursor cookie prefix.
4. Bound response frames, total response bytes and idle gaps. Close the response on normal end, errors, early consumer exit and cancellation.
5. Fail closed on exec/query messages requiring a client response until bidirectional support is implemented.

## Current boundary

The first increment covers one fresh text Run with text deltas, terminal events and usage. The one-shot native request body does not implement application heartbeats, conversation checkpoints, tools or multi-turn history. Those limitations are release gates, not silently supported behavior.
