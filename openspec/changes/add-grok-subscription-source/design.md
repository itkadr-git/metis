## Context

`stream_grok_response` is a lazy async generator of typed `GrokStreamEvent`
records. The model-source machinery (`forwarding.stream_responses`,
`SourceDispatch`, the public wrapper chain in `proxy/api.py`) consumes a
different shape: an eagerly opened `SourceResponsesStream` whose `body`
yields SSE bytes, whose `usage_holder` carries the dispatch observations, and
whose `aclose()` releases the transport exactly once even when the body never
ran. The adapter is the only layer allowed to know both shapes; it stays
unactivated so routing and activation can be designed separately.

## Decisions

### Adapt the existing stream type, do not invent a new one

The adapter constructs a real `SourceResponsesStream` (`body`,
`usage_holder`, `upstream_status_code=200`, `transport`), reusing
`SourceStreamTransport` (single close-task latch) and
`SourceStreamUsageParser(response_shape="responses")`. A second stream type
would fork the settlement and close paths the dispatch owner already owns.
The relay generator is closed through an `AsyncExitStack` pushed onto that
latch, so a never-started body reaches the same release as an iterated one.

### Eager open covers the first frame build, not just the first pull

The open pulls the first event and immediately builds (and validates) its
canonical frame, so every first-event failure -- including a header/type
contradiction -- surfaces before an HTTP 200 exists. Pulling without building
would defer a protocol failure to the body, where it can only fail an already
started stream.

### Framing re-serializes; agreement is enforced, not guessed

Each event is reframed through `format_sse_event` (`event: <type>\ndata:
<json>\n\n`, ASCII-safe JSON, LF-only framing): the public wrapper and
settlement layer classify relayed frames from exactly this canonical shape.
The SSE header and the JSON `type` must agree: a missing (absent or null)
type is filled from a valid header so both the `event:` line and the JSON
carry it; two different non-empty types are a protocol failure
(`502 invalid_upstream_response`) because a frame the public contract cannot
classify consistently must fail closed, not pick a side. A non-string `type`
is neither absent nor a conflicting string: it is relayed untouched as a
data-only frame, preserving the JSON exactly as upstream wrote it.

### The one bound the relay lacks is the adapter's to add

The relay bounds connect, the idle gap (which doubles as the first-event
wait) and per-event/whole-stream bytes, but is deliberately unbounded in
total (`total=None`): a subscription stream may legitimately run for minutes.
A model-source public path needs a finite budget, so the adapter adds
`total_deadline_seconds` (default 600 s, aligned with the source total
budget) through the scheduler/clock seams, expiring the wait per pulled event
even when a trickle keeps resetting the relay's idle window. Expiry is a
`504 model_source_timeout` with the new `total` phase, added to
`forwarding.TimeoutPhase`; no other forwarding behavior changes.

### Truncation ends the body; the wrapper owns the failure

The relay raises `stream_truncated` when the stream ends without a terminal.
After the relay started, the adapter ends its body cleanly on that error --
no terminal, no exception -- so the existing public wrapper synthesizes the
client-visible failure event and `SourceDispatch` records
`model_source_stream_truncated` and releases the reservation. Inventing
`response.completed`/`response.failed` here would fork the failure path the
wrapper already owns. The same error during the open (no event at all) is the
empty-stream verdict instead: there is no started stream to end cleanly.
Cancellation and `GeneratorExit` propagate untouched; only the transport
latch still runs.

### Credential-safe error mapping recodes, never substitutes

Grok failures map to fixed envelopes (`type: "upstream_error"`, fixed
messages, no body or secret echo, `raise ... from None` so tracebacks cannot
leak transport text). Credential rejections (401/403) are recoded to `502
model_source_credentials_error`: surfacing 401/403 to an API-key client would
tell it its own key was rejected. Quota exhaustion and rate limits surface as
429. The upstream HTTP status survives only on `upstream_status_code` for the
request-log row.

### Relay terminal fix is regression-first

Terminal recognition previously read only the SSE `event:` header, so a
payload-only `response.completed` was misreported as `stream_truncated`, and
the relay kept reading (and holding the connection) after a terminal. Both
are fixed in `app/core/clients/grok.py` with regression tests proving the old
behavior wrong first: the payload fallback (typeless `{"error": {...}}`
included, matching `classify_event_type`) and the stop-at-first-terminal
return.
