# Proposal

## Why

An account can reject the requested model in the first event of a successful HTTP connection. Streams handle `model_not_found` there, but the exact ChatGPT account entitlement message can instead arrive as `invalid_request_error` or without an error code. This exposes a stale routing decision to the client even when an eligible account is available.

## What Changes

- Recognize the exact requested-model rejection in the first `error` or `response.failed` event.
- Apply the existing pre-acceptance, ownership, account eligibility and replay constraints without rewriting the public error code.
- Cover both collected JSON and streamed Responses, including accounting and failed replacement selection.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `responses-api-compat`: define first-event entitlement handling and the terminal error when the move cannot succeed.

## Impact

HTTP Responses stream dispatch and retry state, related regression tests, and client guidance. No new configuration or dependencies.
