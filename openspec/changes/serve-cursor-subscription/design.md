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

## Serving increment decisions

6. Serve `cursor_subscription` through the existing `SourceDispatch` chain with a `cursor/` reserved public id space and a mandatory `upstream_model` mapping, mirroring the Grok kind's selection, ownership probes, denials and WebSocket bounce; the OpenAI-compatible sources and every other provider keep their paths untouched.
7. The adapter projects the one-turn text transport onto canonical Responses SSE frames (`response.created`, `response.output_text.delta`, `response.completed` with the decoded `TurnEnded` usage); truncation after the stream started ends the body cleanly without a terminal so the public wrapper synthesizes the failure, matching the Grok relay's contract.
8. Tools, tool choices, system prompts, remote conversations and structured history are refused with typed client errors before any account is acquired -- once on the route guards, once again in the serving opener as defense in depth. No silent flattening.
9. Non-streaming Responses are served through the same pipeline by aggregating the projected stream into the `response.completed` object; a stream without a terminal fails as `invalid_upstream_response` instead of answering a partial response.
10. Credential refresh is one bounded exchange through the durable user API key (stored as the refresh credential at onboarding) plus one retry. The exchange yields no upstream expiry fact, so `persist_rotation` (datetime-required) is deliberately not called: the minted token stays in memory for the one request, nothing is fabricated into the store, and the limitation is a release gate, not silently supported behavior.
11. Health settlement reuses the Grok source's settler machinery verbatim, parameterized by the kind's error-to-health table (credentials to reauth, upstream rate limit to cooldown, interactive capability refusals and request-shape refusals to release, everything else transient).

## Configuration and catalog increment decisions

12. The dashboard creates and edits `cursor_subscription` sources through the same subscription mapping UI as the Grok kind (one `cursor/<public-id>=<upstream-model-id>` line per row), with two kind differences: the stored base URL stays operator-editable (default `https://api2.cursor.sh`, the transport's pinned host), and the streaming capability stays editable because the transport serves both streaming and synthesized non-streaming turns. The mapping helpers share one prefix-parameterized core; the Grok wrappers and their behavior are unchanged.
13. Enabled `cursor_subscription` source models join the operator-visible catalog (`/v1/models` and the Codex `/backend-api/codex/models` listing) beside the OpenAI-compatible kind, gated by the same API-key source scope. The Grok kind stays out of the catalog by design: its public ids are requested directly, and projecting them would change the Grok surface. The reserved `cursor/<slug>` id never collides with the subscription registry, so an unscoped API key selects and serves the source model instead of skipping it.
