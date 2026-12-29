# Proposal

## Why

The default Responses client serializes a text tool result as an array of `input_text` parts. A successful Gemini function step then fails locally on the next turn because replay only accepts strings.

## What Changes

- Accept explicit text-only part arrays alongside strings for the same public call ID.
- Preserve the exact effective text, native order, signatures and continuation checks.
- Reject unrepresentable or over-limit results before any provider I/O.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: Gemini Responses function result compatibility.

## Impact

Internal Gemini replay and its regression tests. No shared request coercion, migration or public registration changes.
