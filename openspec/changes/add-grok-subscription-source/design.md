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

## Decisions (increment 2: the operator-configurable kind)

### One validated kind branch in the existing service; the default stays untouched

`ModelSourceCreateRequest` gains `kind` defaulting to `openai_compatible`, and
`ModelSourceUpdateRequest` gains an optional `kind` that must equal the stored
one. The create path branches once: the OpenAI-compatible branch keeps the
exact pre-existing row construction and validation, the `grok_subscription`
branch runs the fail-closed contract, and every other value is rejected.
Payloads that omit `kind` therefore behave byte-identically to before.

### Kind defaults, not silent coercion or silent acceptance

The shared schema defaults `supports_chat_completions` to true -- right for
the OpenAI-compatible kind, wrong for Grok. On create, omitted capability
fields take the `grok_subscription` kind defaults (Responses enabled, all
other route shapes disabled); an explicitly contradictory value is rejected
rather than coerced. On update, only explicitly set fields are validated, so
omitted fields leave the stored invariant untouched.

### The fixed endpoint and no source API key are structural, not conventions

The Grok subscription free-usage quota lives on the CLI chat-proxy host, and
Grok credentials live in provider accounts, so the create contract pins the
endpoint to the relay client's own `GROK_CLI_CHAT_PROXY_BASE_URL` (one source
of truth, re-exported as `GROK_SUBSCRIPTION_SOURCE_BASE_URL`) and rejects any
`api_key` field: there is nothing to encrypt or store.

### The public id and the upstream mapping are one convention, introduced here

Model rows store the client-visible exact id `grok/<slug>` (one slash,
alphanumeric slug, no leading/trailing separator) and map it to the upstream
Grok model id under the `upstream_model` key in `raw_metadata_json`. The
validation makes the key mandatory; the catalog helper reads the same key and
fails closed (returns `None`) on a row that lost it. No prior convention
existed, so this change defines it in the delta spec.

### The catalog helper reuses the existing projection invariants

`grok_source_models_to_upstream_models` gates on the kind and delegates to
`_to_upstream_model`, so the conservative client-capability defaults, the
`source_request_overrides` strip and the `codex-lb` provider pin hold for
Grok entries too. `source_models_to_upstream_models` keeps its
`openai_compatible` gate -- the existing catalog is untouched -- and the
helper is wired into no route while routing is unactivated.

### Selection and routing stay gated on openai_compatible

No repository, selection or proxy change: their existing kind filters are what
keep a persisted, enabled Grok source unrouted. The delta codifies that
inactivity as a requirement so a later activation change must relax it
deliberately.

## Decisions (increment 3: opt-in public streaming routing)

### The reserved public id space is the ownership primitive

Model rows already store the public exact id `grok/<slug>`; routing treats
every request candidate carrying that prefix as Grok-owned before any
database work. That is what makes the refusals deterministic: a
`grok/`-prefixed model can never be served by a subscription account, so the
unsupported shapes (`stream: false`, `previous_response_id`, uploaded file
references, a terminal compaction trigger, an opaque continuity turn-state)
are answered with fixed `400` envelopes before account selection, and the
misses after the ordinary lookup and the disabled denial get their own
verdicts (`404 model_not_found`, `403 model_source_not_assigned`, `503`)
instead of a ChatGPT round trip. A request without a `grok/`-prefixed
candidate spends no query and keeps every existing path byte-identical.

### Selection widens the kind list; everything else keeps its gate

`find_responses_source_for_model` matches both kinds; the Grok rows can only
pass because the kind pins `supports_responses` on and everything else off,
so chat, audio, embeddings, decisions and system one lookups keep their
`openai_compatible` filter and the catalog projection is untouched. Grok
candidates skip the continuity suppression helper: the surface guard has
already refused every continuity-bearing shape, so a fresh synthesized
turn-state cannot hide a source-owned model from routing. The WebSocket
ownership lookup treats any `grok/<slug>` candidate as source-owned --
whether or not a source declares it -- so unknown ids bounce to HTTP where
the specific refusal answers, and the WebSocket prepare step refuses the
continuity corners the bounce guard never sees.

### One dispatch owner; the adapter and the pool plug in below it

The route keeps using `SourceDispatch` unchanged: claims, reservation,
disconnect-watched open, settlement generator, keepalives, failure synthesis
and row writing are shared. Two seams were added. The opener branch in
`_open_owned_source_stream` substitutes the source model's `upstream_model`
mapping into the wire copy after payload shaping (public model everywhere
else; a lost mapping fails closed before any account is acquired) and calls
the new `grok_serving.open_grok_source_stream`. The dispatch records
`grok_cli_http` as the row's upstream transport via the field the
`SourceDispatch` already carries.

### The serving pool is activated for exactly one consumer

`grok_serving` holds the replica-local `ProviderServingPool` for the Grok
provider and uses the existing egress policy verbatim: the resolved service
route (`scope="service"`) when upstream proxy routing is enabled, direct
egress only as the `route is None` degradation every account-serving path
already uses. An empty pool answers `503 grok_no_active_account`; an
unusable route answers `502 model_source_unreachable`; both before any relay
traffic and with the reservation released. No retry on another account in
this slice: the mapped failure surfaces and pool health is updated instead.

### Lease health settles exactly once, keyed on the upstream outcome

The opener wraps the adapted stream in a plain `SourceResponsesStream` whose
body settles from the stream's own outcome (terminal kind, mapped error
code, client departure) and whose transport latch settles the body that
never started -- the one close path a generator's `finally` cannot reach.
Success credits; credential rejection goes through the pool's conditional
`reauth_required` transition; rate-limit and quota cool down; other mapped
upstream failures cool as transient; a client departure during the open,
before the body, or mid-stream is release-equivalent and never demotes the
account. A settlement failure is logged and swallowed so pool health can
never break the teardown that still owns the relay and the reservation.

### Truncation, deadline and size semantics stay with the adapter

The serving path passes the source idle budget (`source_stream_idle_seconds`)
and keeps the adapter's default 600 s overall deadline and size bounds, so a
Grok-owned stream has exactly the bounds the adapter increment specified;
truncation still ends the body cleanly and lets the public wrapper
synthesize the failure and the dispatch release the reservation.
