## Context

Ownership of a reserved Grok ID is known independently of the model source database. The usual WebSocket fallback on a failed lookup is appropriate only where ownership is unknown. HTTP distinguishes normal selection, the disabled probe, and an ownership probe that ignores key scope.

## Decisions

- Resolve the reserved namespace first for WebSocket. Reuse the existing connect and later-turn errors and reservation cleanup. Keep the existing lookup failure behavior for ordinary subscription names.
- On HTTP, map exceptions at the source lookup boundary to a fixed OpenAI-compatible 503. Keep validation, grant enforcement, admission and provider execution outside this boundary. Do not retry or report a lookup error as absence of a model.
- Explicit compact requests use the Grok claim and the same key and disabled-state checks as Responses. A live assigned source has no remote compact support. Chat Completions has no Grok adapter in this increment, so direct and enforced Grok names receive an explicit refusal for both body shapes.

## Verification

Use the real local ASGI endpoints with disposable data and failing repository doubles. Check response bodies, absence of internal exception text, zero subscription dispatch and zero HTTP reservations. Exercise both transport configurations, both WebSocket endpoints, later-turn reuse and neighboring fallback tests.
