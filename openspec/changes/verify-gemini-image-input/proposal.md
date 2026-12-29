# Proposal

## Why

The internal Gemini catalog advertises image reading on operator opt-in alone. A model can pass discovery and text generation yet fail to read an image. Clients need evidence for each graphics operation.

## What Changes

- Distinguish permission to test vision from verified input support. Report independent availability for input, image generation, edits and preview frames.
- Run a single explicit visual check through the selected project's normal request and settlement path. Accept only the exact visible label in a completed answer.
- Apply the same scoped, expiring evidence to internal discovery and image admission. Preserve text access and operator configuration.

## Capabilities

### New Capabilities

### Modified Capabilities

- `model-source-routing`: verify image reading for a selected Gemini grant, mapping and client scope before advertising or accepting ordinary image input.

## Impact

Internal Gemini mapping, discovery, dispatch and probe tests. Existing image validation, accounting and operator controls apply. No public activation, database migration or scheduled calls.
