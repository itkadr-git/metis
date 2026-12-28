# Proposal

## Why

A Cursor mapping can be provisioned without prices. The request journal currently interprets a missing price as zero and can value unknown cache reads at the ordinary input rate. Operators cannot distinguish incomplete data from a known zero.

## What Changes

- Preserve the exact source-based total or an unknown value on Cursor requests, using the existing subscription valuation rule.
- Show a dash for unknown totals, an explicit zero for a zero tariff, and meaningful precision for small charges in both the table and details.
- Keep client-limit settlement separate from journal valuation.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: Cursor JSON and SSE request valuation, history and display.

## Impact

Source dispatch, request-log persistence and response mapping, dashboard table and details, tests and operator documentation. Existing nullable fields suffice. No new dependencies or external billing requests.
