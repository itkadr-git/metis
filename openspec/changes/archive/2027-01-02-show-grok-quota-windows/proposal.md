# Proposal

## Why

A partial Grok refresh combines two observation times but displays one snapshot date and two unlabeled percentages. Operators cannot tell which quota is running low or whether an older tariff is still current.

## What Changes

- Preserve the last successful observation time of each quota window and distinguish retained data from a new measurement.
- Show usage, remaining percentage, the provider’s period end and the observed plan in Accounts and a bounded operator overview.
- Retain the existing catalog review path, independent of dashboard reads.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `grok-model-source`: operator-visible quota windows, plan changes and evidence freshness.

## Impact

Existing billing JSON, provider and dashboard responses, localized interface and operator guide. No new database objects, provider calls or settings.
