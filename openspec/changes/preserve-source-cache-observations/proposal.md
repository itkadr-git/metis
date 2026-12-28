# Proposal

## Why

Compatible sources lose the difference between an omitted cache counter, an explicit miss and a fully cached prompt. The report intentionally distrusts ambiguous historical endpoints. New rows still look like historical rows, so valid misses and full hits disappear from measured coverage. The earlier Gemini usage translation also manufactured a zero when the counter was absent.

## What Changes

- Carry cache provenance from Chat Completions and Responses usage through both source log writers for buffered and streamed requests.
- Define the offline Gemini usage translation boundary for the same accounting contract. Separate measured values from defaults used for settlement.
- Exercise the existing log and weighted report APIs before and after folding, including historical data and key settlement.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: require trustworthy cached token observations at compatible source and Gemini usage translation boundaries.

## Impact

Source usage parsing, request log writers, tests and API key documentation. Reuse the nullable provenance column and existing report predicates. No migration, backfill, provider enablement, upstream request, routing, pricing or quota policy change.
