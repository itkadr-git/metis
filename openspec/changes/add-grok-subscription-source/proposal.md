## Why

The Metis roadmap adds Grok as a subscription upstream. The serving relay
already exists (`app/core/clients/grok.py`, change `add-grok-provider`), but it
yields typed `GrokStreamEvent` records lazily, and nothing in the model-source
machinery can consume that shape: `SourceResponsesStream` /
`SourceDispatch` expect an eagerly opened byte-frame stream with a usage
holder and an idempotent close. Before routing, selection or activation can
be designed, the adapter that bridges the two contracts must exist and be
verified. Landing it as a separate unactivated increment keeps the public
surface and production wiring untouched while the later layers are designed
against a stable, tested surface.

## What Changes

- **New adapter** `app/modules/model_sources/grok.py`:
  `open_grok_responses_stream(payload, *, access_token, ...)` opens one Grok
  Responses stream eagerly -- the first relayed event arrives before the call
  returns -- and returns a stream that satisfies the existing
  `SourceResponsesStream` / `SourceDispatch` contract.
- **Eager-open failure mapping**: every pre-stream failure (egress guard,
  transport loss, HTTP rejection, non-SSE 200, a stream closed before its
  first event, an overall-deadline expiry, a first-event protocol failure)
  surfaces as a `ModelSourceForwardingError` before any HTTP 200 exists.
  Grok credential rejections are recoded to 502 (never 401/403, which an
  API-key client would read as its own key being rejected); quota and rate
  limits surface as 429; upstream bodies and secrets are never echoed and
  every message is fixed; the upstream HTTP status survives only on
  `upstream_status_code`.
- **Canonical framing with type agreement**: each relayed chunk is exactly one
  complete `format_sse_event` frame. A missing JSON `type` is filled from a
  valid SSE `event:` header; a contradiction between the two is a protocol
  failure (`502 invalid_upstream_response`); a non-string `type` is relayed
  untouched.
- **Usage holder through the existing parser**: the adapter feeds every frame
  through `SourceStreamUsageParser(response_shape="responses")`, so response
  id, created envelope, terminal kind, delta chars and usage are recorded
  exactly as the dispatch owner expects, and `first_frame_at` is stamped when
  the eager open returns with the first event in hand.
- **An overall deadline the relay does not have**: `total_deadline_seconds`
  (default `GROK_SOURCE_TOTAL_DEADLINE_SECONDS = 600`) bounds the whole
  adapted stream through the scheduler/clock seams, on top of the relay's
  connect, first-event/idle and size bounds; expiry is a `504
  model_source_timeout` with the new `total` phase (added to
  `forwarding.TimeoutPhase`). The public path never runs with an infinite
  total.
- **Truncation and cancellation semantics**: a truncation after the relay
  started ends the body cleanly, without a terminal and without an error, so
  the existing public wrapper synthesizes the client-visible failure event
  and `SourceDispatch` settles the attempt as a released error; no terminal
  event is ever invented. Cancellation and `GeneratorExit` propagate as-is
  and are never turned into upstream failures.
- **Idempotent close**: the stream's `aclose()` releases the relay exactly
  once, including for a body that was never iterated.
- **Relay terminal fix** `app/core/clients/grok.py`: terminal events are now
  recognized from the SSE `event:` header or from the payload `type` alone (a
  typeless `{"error": {...}}` record is the `error` terminal), and the relay
  stops reading at the first terminal. Regression-tested: without the payload
  fallback a compliant stream was misreported as `stream_truncated`, and
  bytes after a terminal were read.
- **Deterministic tests** under `tests/unit/test_model_sources_grok.py` (fake
  relay, virtual clock/scheduler) plus regression tests in
  `tests/unit/test_grok.py`.

- **Operator-configurable source kind** (second increment): the
  model-source create/update service and schemas accept
  `kind: "grok_subscription"` with fail-closed validation -- the fixed public
  endpoint `https://cli-chat-proxy.grok.com/v1`, no source API key (Grok
  credentials live in provider accounts), Responses streaming only (kind
  defaults on create, explicit contradictions rejected), public exact model
  ids `grok/<slug>` with a mandatory `upstream_model` mapping in
  `raw_metadata_json`, an immutable kind, and unknown kinds rejected. The
  `openai_compatible` default behavior is unchanged for payloads that omit
  `kind`.
- **Narrow inert catalog helper**: `grok_source_models_to_upstream_models`
  and `grok_source_upstream_model_id` map enabled Grok source models through
  the existing `_to_upstream_model` invariants (override stripping, codex-lb
  provider) without touching `source_models_to_upstream_models`. The helper
  is unwired from any route.

Not in this change: routing, selection or request forwarding for the kind --
selection, the repository queries and the proxy stay gated on
`openai_compatible`, so an enabled Grok source persists but is never routed;
any dashboard/frontend surface for the kind; automatic source creation during
provider onboarding.

## Capabilities

### New Capabilities

- `grok-model-source`: the Grok subscription model-source surface -- the
  adapter contract (eager open, canonical frames and type agreement, usage
  holder, overall deadline, truncation/cancellation, close idempotency,
  credential-safe pre-stream errors) plus the operator-configurable
  `grok_subscription` source kind: the fixed-endpoint, no-API-key,
  Responses-only config contract with public `grok/<slug>` ids and the
  mandatory `upstream_model` mapping, the inert catalog helper, and the
  selection/routing inactivity that keeps the kind config-only.

### Modified Capabilities

- (none -- `grok-serving` is still being introduced by the active change
  `add-grok-provider`; this change contributes two further requirements to it
  as ADDED deltas, not modifications of a canonical spec.)

## Impact

- Code: `app/modules/model_sources/grok.py` (new),
  `app/core/clients/grok.py` (terminal recognition only),
  `app/modules/model_sources/forwarding.py` (`TimeoutPhase` gains `total`),
  `app/core/openai/model_registry.py` (third source kind constant),
  `app/modules/model_sources/schemas.py`, `service.py` (kind-aware
  create/update validation), `catalog.py` (Grok helper constants and
  mapping).
- Tests: `tests/unit/test_model_sources_grok.py` (new),
  `tests/unit/test_grok.py` (terminal regression),
  `tests/unit/test_model_sources_service.py`,
  `tests/unit/test_model_sources_catalog.py`,
  `tests/integration/test_model_source_grok_config.py` (new).
- OpenSpec: `openspec/changes/add-grok-subscription-source/` (new).
- No schema migration, no `CODEX_LB_*` settings, no routing or public-API
  wiring, no dashboard surface.
