# Proposal

## Why

The Responses adapter can deliver a final image twice when only one copy carries its ID. Its JSON collector also loses a complete file when the terminal entry contains only metadata, and can hide a previous failed image behind a later success.

## What Changes

Reconcile completed image items at the same confirmation boundary for collected and streamed Images responses. Preserve file bytes, identity, order, usage and the existing per-request limits. Reject contradictory results without another dispatch.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `images-api-compat`: define how the provisional result and its terminal copy identify a single image, including a missing ID or omitted file.

## Impact

Responses-backed generation and edit routes, compatibility tests and operator notes. The native non-streaming GPT Image 2 body validator remains separate.
