# Proposal

## Why

A denied or cancelled Gemini Web turn can release its profile while the sign-in grant is absent. If the same evidence reappears before another request, the old generation can resume despite that loss of authority.

## What Changes

- Recheck the local identity grant when an operation decision returns or fails and before returning an occupied profile to service.
- Keep an observed invalidation final for that generation. Preserve the outcome of the turn and the usability of sessions whose identity remains valid.

## Capabilities

### New Capabilities

### Modified Capabilities

- `model-source-routing`: require the worker to observe grant loss at failed authorization and release boundaries for both text and images.

## Impact

Worker-local Gemini Web registry, integration tests and session lifecycle documentation. No schema or public route changes.
