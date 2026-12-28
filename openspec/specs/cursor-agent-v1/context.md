# Cursor Agent v1: HTTP turns

See the [protocol and HTTP requirements](spec.md) and [client guide](../../../docs/api-keys.md#continuing-a-cursor-conversation).

The native client returns the stream once it has received HTTP/2 response headers. A peer can wait for the full Run before sending those headers, so the HTTP adapter claims the turn and sends the framed Run in the initial body. After endpoint discovery, the adapter rechecks the grant and turn before submitting the Run to the native client. The runner inherits that claim for context, KV and tool replies. A standalone runner on an empty stream sends the Run itself. `tests/integration/test_cursor_native_run.py` checks both header orders using a loopback TLS peer and `CODEX_LB_NATIVE_EGRESS_TEST_BINARY`.

The HTTP adapter releases its account after publishing the caller's tool invocation. It starts a fresh Run from the next request's full history, so a client can spend time executing a tool without holding the upstream stream open. This differs from a live runner that can still answer a pending MCP request within its owned generation.

For example, `user: look up → function_call: lookup(c1) → function_call_output: c1` is one ordered history. The action is the [donor's full-history continuation](../../../app/third_party/cursor_agent_v1/PROVENANCE.md). Repeating the lookup request as the action would place it after its own result. If the caller adds `user: summarize` at the end, that new question becomes the action instead.

History is scoped to the current request. A call ID matches an earlier call in that transcript; it is not an upstream conversation handle. A missing or repeated result fails validation. After a disconnect, only the client's complete transcript can supply the next Run's context. A cancelled request may show estimated usage when the provider did not send terminal counts.

`tests/integration/test_cursor_http_turns.py` exercises the HTTP adapter with a local Connect peer that reads the transmitted history. `tests/integration/test_cursor_http_disconnect.py` covers interruption and reuse. Live model behavior and the provider bill require an authorized account.
