## Why

Cursor onboarding now stores an exchanged access token, but Metis cannot use it for inference. The next provider stage needs a separate Cursor Agent v1 transport with bounded bidirectional Connect framing, structured conversations, client tools and cancellation. Codex must remain isolated from this path.

## What Changes

- Add a dedicated `cursor-agent-v1` client layer, starting with bounded Connect frames, gzip decoding and credential-safe terminal errors.
- Extend the existing native egress boundary for HTTP/2 bidirectional streams instead of adding a Go sidecar or a new Python runtime package.
- Add structured history, conversation ownership, function call/result handling and Responses streaming in subsequent tasks of this change.
- Preserve the upstream MIT notices and pinned provenance for adapted protocol code.

Cursor onboarding and usage stay unchanged. Production rollout and live acceptance happen only after offline protocol and route checks pass.

## Capabilities

### New Capabilities

- `cursor-agent-v1`: bounded Connect transport, credential-safe terminal handling, structured conversations and client-tool lifecycle for Cursor subscription serving.

### Modified Capabilities

- `subscription-release-scope`: later tasks will admit only the completed Cursor serving path; this proposal does not enable it yet.

## Impact

- New isolated modules under `app/core/clients/cursor_agent_v1/` and their unit tests.
- Later native egress, model-source and route integration.
- Third-party MIT notices under `app/third_party/cursor_agent_v1/`.
