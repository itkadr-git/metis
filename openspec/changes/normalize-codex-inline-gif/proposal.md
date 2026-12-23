## Why

The Codex image bypass forwards GIF data URLs verbatim. A decoder error can interrupt a turn, including one replaying an earlier screenshot. The current bridge tests use a mislabelled PNG fragment for the unsupported-media case, so they cannot detect this failure.

## What Changes

- Convert the first displayable frame of a bounded inline GIF to a static PNG before Codex dispatch. Reject unreadable or oversized GIFs locally with a safe error.
- Preserve ordinary image data, file-reference checks, tool results and prompt-cache identity. Keep source adapters independent of Codex preprocessing.
- Include Pillow in the server dependencies for format-restricted decoding and verify actual output pixels in transport tests.

## Capabilities

### New Capabilities
- `codex-inline-gif`: bounded conversion for subscription image input.

## Impact

Codex HTTP, bridge and WebSocket input preparation, dependency lock, transport tests and operator documentation. No storage migration.
