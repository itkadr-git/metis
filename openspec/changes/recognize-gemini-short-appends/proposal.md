# Proposal

## Why

Gemini diagnostics classify the second question about an image and the next image addition as resets even when the complete prior input is replayed. The anonymous thread matching threshold is too conservative for observing an already scoped, explicit conversation.

## What Changes

- Recognize a full append in a known Gemini conversation even when the previous history contains fewer than four messages.
- Keep the existing rules for sliding windows and truncated evidence. Keep measured cache counts independent of the diagnostic label.
- Verify image history and replacement using both request formats and delivery modes.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: distinguish short Gemini appends from replacement and partial overlap.

## Impact

Only the local Gemini prefix observation and its tests. No changes to routing, cache keys, provider requests, client endpoints, billing or schema.
