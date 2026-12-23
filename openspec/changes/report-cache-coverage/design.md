## Context

The accounting path needs an integer even if an upstream did not measure cache use. A cache measurement instead requires a valid input count and an explicit cached count in range. The two values serve different purposes.

## Decisions

- Add a nullable observation flag on the existing log row. For Grok use the validated Responses parser flag, storing NULL cached tokens for absent or invalid counters. Existing unmarked model-source rows can contain normalized zeroes or counts clamped to input; only strict interior positive counts are unambiguous. Native nullable token counts keep their existing meaning. Do not manufacture measurements from estimates, connection reuse or affinity.
- Sum measured request count, measured input and measured cached input at the existing grain. Use request count less errors and cancellations for coverage. Zero input with an explicit zero counts as a measurement but cannot provide a ratio by itself. Compute the ratio after aggregation; no mean of per-request ratios. Keep snapshots from older builds readable.
- Thread diagnostics retain the separate long-prefix threshold and numeric wire contract. Exclude unknown measurements and use the sample size to distinguish an empty sample on screen.

## Migration and rollback

Old buckets start with zero measured requests and sample tokens; past totals and watermarks survive. Never force a refold of pruned history. Old writers can omit the nullable flag and new defaulted measures. A downgrade removes only the added fields, losing their measurement detail; keep the expanded schema when rolling back the application.
