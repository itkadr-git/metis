# Proposal

## Why

A web reply can repeat a snapshot, revise text already shown or change a chat identifier before the stream fails. Appending driver deltas or sharing its mutable session with the next turn can corrupt the visible answer and the next request.

## What Changes

- Project bounded cumulative snapshots into one Responses text stream and its matching buffered result.
- Advance an internal conversation only after a complete, authorized turn with an exact client history prefix. Keep the last confirmed state available after cancellation or failure.
- Exercise the boundary with an injected, isolated source. Keep model discovery and live provider activation separate.

## Capabilities

### New Capabilities

### Modified Capabilities

- `model-source-routing`: define the internal Gemini Web text exchange and its continuation and failure rules.

## Impact

Gemini response projection, a local text exchange, and contract tests. No additional dependency, public route, database change or background process.
