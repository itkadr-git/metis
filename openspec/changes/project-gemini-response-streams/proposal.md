# Proposal

## Why

The previous translator exposed tool calls before terminal validation, treated a missing finish reason as success in JSON and ignored an error frame after STOP in a 200 stream. The new signed-tool and usage translations need a single terminal decision for both delivery modes.

## What Changes

- Translate native Gemini response chunks into ordered Responses events and collect the same terminal for JSON.
- Emit visible text incrementally, but hold actionable calls until a validated successful end. Attach prospective tool history only to successful completion.
- Classify blocked, broken and truncated exchanges explicitly and report measured usage without exposing native diagnostics.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: define the Gemini completion and streaming boundary.

## Impact

Internal adapter, source usage observations, tool history and offline tests. The isolated connector release scope still applies.
