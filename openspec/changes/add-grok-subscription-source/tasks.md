## 1. Adapter module

- [x] 1.1 Add `app/modules/model_sources/grok.py` with the eager-open helper
  `open_grok_responses_stream`: pull the first relayed event before returning,
  map every pre-stream failure to a fixed `ModelSourceForwardingError`, and
  return a `SourceResponsesStream` whose body, usage holder and idempotent
  `aclose()` satisfy the `SourceDispatch` contract.
- [x] 1.2 Implement the canonical framing with the SSE-header/JSON-type
  agreement rules (fill a missing type from a valid header, protocol failure
  on contradiction, non-string type untouched) and the prebuilt-first-frame
  validation so a first-event protocol failure is also pre-200.
- [x] 1.3 Implement the adapter-added overall deadline (default 600 s, phase
  `total`) through the scheduler/clock seams, and extend
  `forwarding.TimeoutPhase` with `total`.
- [x] 1.4 Implement truncation (clean end without a terminal), cancellation
  passthrough, and the `SourceStreamTransport`-latched idempotent close
  covering a never-started body.

## 2. Relay terminal semantics

- [x] 2.1 Recognize terminal events from the SSE header or the payload `type`
  alone (typeless `{"error": {...}}` record included) in
  `app/core/clients/grok.py`.
- [x] 2.2 Stop the relay at the first terminal: bytes after it are never read.

## 3. Tests

- [x] 3.1 Cover eager open (first event pulled before return, argument
  pass-through, empty-stream verdict) and the pre-stream error mapping table
  (credential recode, 429 classes, transport, generic fallback) with no
  body/secret echo.
- [x] 3.2 Cover canonical framing, type agreement (fill, conflict at open and
  mid-stream, data-only records, non-string types, payload-only terminals)
  and the holder observations (response id, created envelope, output item,
  delta chars, usage, terminal kind, first frame).
- [x] 3.3 Cover truncation (clean mid-stream end, transport loss, direct-path
  upstream error), idle and oversize bounds, the overall deadline (mid-stream,
  at open, finite default) with the virtual scheduler, cancellation
  (`GeneratorExit` and task cancel) and the close matrix (never-started body,
  early close, full relay, double close).
- [x] 3.4 Add regression tests to `tests/unit/test_grok.py` for payload-only
  terminals, the typeless error terminal, no reads past the first terminal,
  and the payload-only non-terminal control that still truncates.

## 4. Verification

- [x] 4.1 `uv run pytest tests/unit/test_model_sources_grok.py
  tests/unit/test_grok.py tests/unit/test_model_sources_forwarding.py
  tests/unit/test_source_dispatch.py`.
- [x] 4.2 `uv run ruff check .` and `uv run ruff format --check .` on the
  touched files; `uv run ty check`.
- [x] 4.3 `npx --yes @fission-ai/openspec@1.16.0 validate --type change
  --strict --no-interactive -- add-grok-subscription-source` and
  `validate --specs` stay green.

## 5. Operator-configurable `grok_subscription` kind

- [x] 5.1 Add `MODEL_SOURCE_KIND_GROK_SUBSCRIPTION` next to the existing
  source-kind constants and accept `kind` on the model-source create (default
  `openai_compatible`, unchanged) and update (immutable, must equal the
  stored kind) contracts.
- [x] 5.2 Add the fail-closed service validation: fixed public endpoint
  (`GROK_SUBSCRIPTION_SOURCE_BASE_URL`), no source API key stored, kind
  capability defaults on create (Responses enabled, chat/audio/embeddings/
  decisions/systemone disabled) with explicit contradictions rejected on
  create and update, public exact `grok/<slug>` model ids, and a mandatory
  non-empty `upstream_model` string in `raw_metadata_json`; unknown kinds are
  rejected.
- [x] 5.3 Add the narrow inert catalog helpers
  `grok_source_models_to_upstream_models` and `grok_source_upstream_model_id`
  (public-id slugs, `upstream_model` mapping, `source_request_overrides`
  stripped, existing OpenAI-compatible projection untouched).

## 6. Tests

- [x] 6.1 Unit service tests: valid Grok create/update (kind, fixed endpoint,
  no stored key, capability defaults and contradictions, model ids and
  mapping), kind immutability, unknown kinds, and the OpenAI-compatible
  default regression.
- [x] 6.2 Unit catalog tests: helper mapping for enabled Grok sources,
  override stripping, disabled-source/model skips, `upstream_model` fail
  closed, and the existing projection ignoring Grok sources.
- [x] 6.3 Integration API tests (`tests/integration/
  test_model_source_grok_config.py`): real create/update/list through
  `/api/model-sources`, the rejection matrix (kind, endpoint, key,
  capabilities, ids, mapping), the OpenAI-compatible default regression, and
  Grok models staying out of the dashboard model list.

## 7. Verification

- [x] 7.1 `uv run pytest tests/unit/test_model_sources_service.py
  tests/unit/test_model_sources_catalog.py
  tests/integration/test_model_source_grok_config.py
  tests/unit/test_model_sources_grok.py` on an isolated SQLite database.
- [x] 7.2 `uv run ruff check .`, `uv run ruff format --check .`, `uv run ty
  check` -- green on every touched file; the remaining whole-tree
  diagnostics come from concurrent in-flight files outside this change.
- [x] 7.3 `npx --yes @fission-ai/openspec@1.16.0 validate --type change
  --strict --no-interactive -- add-grok-subscription-source` and
  `validate --specs` stay green.

## 8. Dashboard configuration

- [x] 8.1 Add kind-aware create/edit forms with fixed Grok endpoint and capabilities.
- [x] 8.2 Edit per-line public/upstream mappings without sending a source API key.
- [x] 8.3 Cover create/edit/schema/helper behavior and all five locales; typecheck, lint and focused tests pass.

## 9. Opt-in public streaming routing

- [x] 9.1 Widen the Responses source query to both kinds and add the
  state-agnostic `find_grok_subscription_claim_for_model` probe; keep chat,
  audio, embeddings, decisions and system one gated on `openai_compatible`.
- [x] 9.2 Add the `grok/<slug>` candidate helper and make the WebSocket
  ownership lookup treat any Grok-owned candidate as source-owned; skip
  continuity suppression for Grok-owned models on the HTTP routes.
- [x] 9.3 Add the pre-selection surface guard on `/v1/responses` and the
  native `/responses` (stream required, no `previous_response_id`, no file
  pins, no compaction trigger, no opaque turn-state) and the ownership-miss
  refusals (404/403/503) after the disabled denial; kind-aware
  `model_source_disabled` messages.
- [x] 9.4 Add `grok_serving.open_grok_source_stream`: pool acquire, service
  egress route or the routing-disabled direct-egress degradation, adapter
  open with the source idle budget, and exactly-once lease health
  (success/auth/conditional reauth/rate/quota/transient, disconnect
  release-equivalent).
- [x] 9.5 Wire the dispatch: Grok opener branch with the wire-only
  `upstream_model` substitution, `grok_cli_http` upstream transport
  attribution, and the compact-route refusals; the WebSocket prepare step
  refuses continuity-bearing Grok creates.
- [x] 9.6 Keep the uncommitted `upstream_transport` field change in
  `SourceDispatch` (default `openai_compatible_http`, Grok sources set
  `grok_cli_http`) and its unit test intact.

## 10. Tests

- [x] 10.1 Integration through real `POST /v1/responses`
  (`tests/integration/test_grok_subscription_responses.py`): success with
  live SSE, usage, reservation settlement and request-log row; no-active
  account 503; rate-limit 429 with pool cooldown; credential rejection 502
  with conditional reauth; transport failure; unknown/disabled/unassigned
  refusals without Codex fallback; allowlist key; stream:false /
  previous_response_id / file pin / compaction refusals; WebSocket
  ownership bounce evidence; disconnect during open / before body / after
  delta; truncation; no second relay call.
- [x] 10.2 Regression: source dispatch/routing, source selection errors,
  forwarding, catalog, service, adapter and relay suites stay green on an
  isolated database.

## 11. Verification

- [x] 11.1 `uv run pytest` focused battery (576 unit+integration) plus
  `tests/integration/test_model_source_dispatch.py` and
  `test_model_source_routing.py` (165) on
  `/tmp/metis-grok-routing-tests.sqlite3`, removed afterwards.
- [x] 11.2 `uv run ruff check` / `ruff format --check` clean on every touched
  file; `uv run ty check` clean on every touched file; remaining whole-tree
  diagnostics come from concurrent in-flight files outside this change.
- [x] 11.3 `scripts/check_proxy_timing_seams.py`,
  `scripts/check_cancellation_safety.py`, `scripts/check_proxy_architecture.py`,
  `scripts/check_settings_tiers.py` pass.
- [x] 11.4 `openspec validate --type change --strict` valid; canonical
  `model-source-routing` and `account-providers` validate strict
  (`model-catalog-compat` keeps its pre-existing long-requirement warnings
  from earlier work, with only the stale routing-phase phrase updated).
