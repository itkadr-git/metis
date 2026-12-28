# Proposal

## Why

The isolated Gemini adapter validates signed tool steps but cannot yet produce the generateContent body for a normalized Responses request. The earlier translation emitted flat tool declarations, dropped strict mode and accepted a forced function outside the declared set. The current history translator rejects ordinary assistant replies and leading developer instructions.

## What Changes

- Prepare a bounded, immutable request from normalized text messages, instructions, generation controls and scoped tool history for both delivery modes.
- Emit native function declaration groups with JSON Schema and explicit function selection. Apply the same restrictions to returning calls.
- Refuse unsupported instructions, content and options locally. Keep routing, authorization and session metadata outside the native request body.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: define the normalized Gemini request contract and the connection between function selection and projected calls.

## Impact

Internal adapter, tests and capability context. No new routes, source kinds, authentication, deployment or provider traffic.
