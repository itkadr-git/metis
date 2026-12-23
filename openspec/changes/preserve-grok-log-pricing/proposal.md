## Why

Grok request history currently gets the key settlement fallback of zero when the model has no rates. Small positive amounts can also display as zero. Operators need to distinguish unavailable cost from a zero catalog calculation.

## What Changes

- Preserve missing prices and explicit zero amounts separately in Grok request history, including when cache or usage is incomplete.
- Read the stored Grok amount without applying a later price list or a default OpenAI price.
- Show unpriced, zero and small positive amounts distinctly in the request list and details.

## Capabilities

### Modified Capabilities
- `model-source-routing`: Grok-attempt cost observation and display.

## Impact

Uses existing nullable request-log columns. Source-key settlement, admission and the existing aggregate report contracts remain independent of this diagnostic.
