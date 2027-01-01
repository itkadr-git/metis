# Proposal

## Why

Codex preserves tool field order on the wire and uses an order-insensitive affinity hash. Operators can see a cache count per request but cannot compare a field permutation with an exact repeat and a content edit under the same conditions.

## What Changes

Add an explicitly confirmed tool comparison to the existing operator cache diagnostic. Show its own estimated cost, use a single account and model, and present measured provider cache ratios and coverage for the three variants. Keep the existing cross-account probe independent of the experiment.

## Capabilities

### New Capabilities

### Modified Capabilities

- `proxy-runtime-observability`: provide a bounded, privacy-preserving Codex tool cache comparison in Settings.

## Impact

Operator API, cache probe service and sender, Settings diagnostic, tests, and operator guide. Uses the existing hourly budget and permission. No schema migration.
