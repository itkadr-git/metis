# Tasks

## 1. Establish the request boundary

- [x] 1.1 Compare the old translation with the native generateContent schema and reproduce missing declarations, silent strict-mode loss and unsupported multi-turn text.
- [x] 1.2 Cover normalized native and v1 requests, tool selection and signed continuation through a local provider.

## 2. Implement request translation

- [x] 2.1 Preserve normalized instructions, user and assistant messages and verified signed batches in an immutable, size-bounded request.
- [x] 2.2 Translate ordered JSON Schema declarations, function choice and generation options; enforce the selected function on return.
- [x] 2.3 Sync the capability and translation boundaries.

## 3. Verify

- [x] 3.1 Check request and response round trips, pre-transport refusals and release isolation.
- [x] 3.2 Run lint, type checks and strict OpenSpec validation.
