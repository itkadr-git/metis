## Why

The Images SSE translator can flush a pending result after upstream EOF, ignores image results present only in `response.completed.output`, and can break an open client connection on a late proxy exception. A preview or an item alone cannot establish that generation finished.

## What Changes

- Deliver each preview immediately and keep generated results provisional until the upstream completion event.
- Handle terminal-only image results and failures, preserve result order and attach reported usage once.
- Return an Images error and a single end marker after an interrupted stream. Exercise the public and Codex routes with fragmented PNG events.

## Capabilities

### Modified Capabilities
- `images-api-compat`: terminal conditions for streamed generation and editing.

## Impact

Images streaming translation, HTTP delivery, local integration tests and client guidance. No migration or configuration changes.
