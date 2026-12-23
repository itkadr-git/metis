## Decisions

Project the Grok wire copy once before admission. Apply the existing metadata filter first, then reconcile the original choice with declarations actually retained. A disabled choice remains `none` even when all hosted tools disappear. A required tool must exist; function names match exactly, and an allowlist is intersected with surviving declarations. When the intersection is empty return a fixed client error rather than widening permissions. Keep other sources on their existing projection contract.

Validate Grok output before emitting call items, argument fragments or terminal output. A provider returning a tool invocation despite `none` produces a fixed failure, never an executable call. Full history remains input data. Unknown plan or missing capabilities cannot justify adding search declarations.

Compare tool declarations by the existing isolated routing digest. Keep only the last successful observation within a bounded worker-local lifetime. Distinguish changed content from reordered fields by comparing the wire and canonical digests. Do not reorder the wire, change the provider cache key or log the tools, instructions, session, digests or identifiers. Local changes and provider-reported cache counters are independent.

## Verification

Exercise v1 and native Responses with JSON and SSE over a loopback provider, including a model without hosted tools, one with search, and synthetic provider policy violations. Compare unchanged, reordered and edited tool schemas to the reported counts. Check generic source filtering, state ownership, usage reservations and WebSocket denial.
