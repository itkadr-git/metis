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
