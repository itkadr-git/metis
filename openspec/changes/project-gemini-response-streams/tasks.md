# Tasks

## 1. Confirm the failure boundary

- [x] 1.1 Check the original projector with an early call, error after STOP and JSON lacking a finish reason.
- [x] 1.2 Cover delivery through the public and native Responses stream wrappers using synthetic provider chunks.

## 2. Implement the internal projector

- [x] 2.1 Translate visible text, validated signed steps and final usage into stable Responses items, events and a matching buffered completion.
- [x] 2.2 Enforce limits and authoritative failures, including mid-stream rejections and truncation, with no tool publication on failure.
- [x] 2.3 Sync the capability and context.

## 3. Verify

- [x] 3.1 Check projection, compatibility, usage, tool history and connector isolation with local tests.
- [x] 3.2 Run lint, type checks and strict OpenSpec validation.
