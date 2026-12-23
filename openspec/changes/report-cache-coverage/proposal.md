## Why

The Grok Responses parser knows when the upstream omitted a cache counter, but logging currently persists the accounting fallback as a measured zero. Totals alone cannot distinguish a cold request from an unmeasured one after the hourly fold.

## What Changes

- Preserve the presence of validated Grok cache data in the request log for both HTTP Responses forms.
- Retain the successful measured sample in the existing hourly fold and filterable reports. Use the same measurement rule in long-prefix diagnostics.
- Present weighted cache share and successful-request coverage together, distinguishing zero from missing data.

## Capabilities

### Modified Capabilities
- `model-source-routing`: Grok usage observation at log time.
- `report-aggregation`: permanent cache sample and raw complement.
- `reports`: summary fields and dashboard display.

## Impact

One additive database revision. No change to source transport, affinity, reservation settlement, pricing or the scope of existing report totals.
