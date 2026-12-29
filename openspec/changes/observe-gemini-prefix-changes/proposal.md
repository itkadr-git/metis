## Why

Internal Gemini dispatch preserves the selected conversation and provider usage, but gives no indication whether the history still overlaps after trimming or whether the transmitted function declarations changed. Signed replay also compares the caller's tool wrapper rather than the effective declaration sent upstream.

## What Changes

- Compare the ordered effective declarations in signed replay, independently from diagnostic comparisons.
- Observe history continuity and tool changes on completed project turns, using the existing bounded digest-window and schema comparison rules.
- Keep only safe change categories and observed token counts in the diagnostic event. Exercise controls, changed inputs and recovery from failed attempts.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: internal Gemini signed replay and prefix diagnostics.

## Impact

Internal adapter, dispatch and regressions. Local observations only; no new public connector, database fields or upstream cache controls.
