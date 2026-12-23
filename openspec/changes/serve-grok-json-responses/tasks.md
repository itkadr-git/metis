## 1. Reproduce

- [x] 1.1 Exercise explicit JSON and omitted flags through both HTTP paths. Explicit JSON returned 400, both v1 default paths reached the generic forwarding trap and native SSE exposed the mapped model ID.
- [x] 1.2 Cover terminal failures, truncation, missing usage and cancellation on a limited key.

## 2. Serve

- [x] 2.1 Enforce the upstream capability for Grok independently of the client format, retaining other route guards.
- [x] 2.2 Share the stream opener, public model projection and terminal output across both formats. Use one bounded completion and the existing settlement path.

## 3. Verify

- [x] 3.1 Check route parity, scope, accounting, cleanup, WebSocket and neighboring source behavior. Final local groups: 218 failure and forwarding cases, 115 HTTP parity, relay and dispatch cases, including real HTTP exchanges with loopback SSE. The earlier guard and neighboring-source run passed 228 checks, with dispatch overlap. External provider acceptance is separate.
- [x] 3.2 Synced canonical requirements and context. Strict change and model-source-routing validation, 80/80 regular canonical checks, make lint and ty passed.
