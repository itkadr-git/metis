# Proposal

## Why

Generated images and previews contain private content. Responses currently use different HTTP cache rules, and the native result can include provider download links alongside inline data. A provider URL need not enforce the caller's Metis key policy.

## What Changes

- Give successful Images JSON and SSE responses a consistent private, non-storable HTTP policy.
- Keep delivery inline, dropping provider download URL fields while retaining image content, IDs and usage.
- Verify separate keys, key expiry, deletion, external edit references and the boundary between the Images API and the optional operator archive.

## Capabilities

### Modified Capabilities

- `images-api-compat`: access and delivery for existing image generation and edit routes.

## Impact

The Images response surface, HTTP storage policy for operator archive reads, their tests and documentation. No new storage, shared links, or job endpoints.
