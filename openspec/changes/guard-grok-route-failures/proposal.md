## Why

WebSocket ownership currently checks the source catalog before the reserved `grok/` prefix. A lookup failure then permits subscription selection. Chat Completions can also pass a Grok name to another source or a subscription. HTTP source lookup errors need a safe service-level response, and compact must distinguish a live unsupported Grok source from a disabled one.

## What Changes

- Resolve Grok WebSocket ownership before any catalog query, including the effective model of a key and the original source candidate.
- Return a safe 503 on HTTP catalog lookup failures, preserving the existing model, assignment, and disabled-source verdicts.
- Refuse unsupported Grok Chat requests before routing or accounting and return the correct compact error for a live assigned source.

## Capabilities

### Modified Capabilities

- `model-source-routing`: isolate Grok requests across WebSocket, native Responses, v1 Responses, compact and Chat Completions.

## Impact

Changes the Grok routing guards and their regression tests. No storage or deployment changes.
