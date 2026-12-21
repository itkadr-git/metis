## Why

Metis can onboard Cursor accounts but cannot serve model requests through a Cursor subscription. Cursor Agent v1 uses HTTP/2, Connect binary framing and protobuf messages, so the generic OpenAI-compatible upstream path cannot be reused directly.

## What Changes

Deliver Cursor subscription serving in bounded increments:

- Add a native-egress Agent v1 text streaming transport with pinned protobuf fields, Connect framing, bounded reads and credential-safe failures.
- Connect the transport to the existing provider serving pool and model-source dispatch in a later increment.
- Add conversation/tool compatibility only through separately verified increments; the initial transport deliberately fails closed when an upstream interaction requires a client reply.

## Capabilities

### New Capabilities

- `cursor-serving`: subscription-backed Cursor Agent v1 transport and its serving integration.
