## Why

Two authorized Gemini API projects may share a key, public model and client session. The project adapter knows the selected scope, but the dispatch log derives its conversation only from generic HTTP headers. Reports can therefore merge unrelated threads or lose both. A model-level total cannot show which project reported cache data.

## What Changes

- Attribute internal Gemini attempts to a scoped opaque conversation and record the selected lease's local account reference using the existing protected log fields.
- Compare measured cache share and coverage for two sources in one bounded, retained-log query using the same client key and model. Keep the existing permanent summary intact.
- Verify identical interleaved requests through both delivery modes, isolation and report behavior on partial coverage and retention.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: scoped local conversation identity and validated route evidence.
- `reports`: internal comparison of cache observations by model source.

## Impact

Internal adapter, dispatch logging and reports. Uses existing columns and source/time index. No schema migration, public route or additional provider request.
