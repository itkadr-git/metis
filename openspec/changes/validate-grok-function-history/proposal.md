## Why

Grok accepts a complete Responses input on every turn. Existing transport checks do not match tool outputs to their originating calls. Passing an orphan or a duplicate to the provider spends an account attempt on an invalid conversation. Source overrides can also replace a previously checked input.

## What Changes

- Validate normalized stateless Grok function history on both HTTP routes before admission. Preserve caller order and opaque IDs, including parallel results in reverse order.
- Protect conversation and tool fields from Grok source overrides. Retain normal options merging and namespace normalization.
- Exercise a complete conversation including two tools through JSON and SSE with a local upstream and limited keys.

## Impact

`model-source-routing`, Grok request policy and Responses projection. No account schema change or persistent conversation state.
