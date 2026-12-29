# Proposal

## Why

Gemini enrollment observes the whole generation catalog. Using that observation as a setup request could map more than the chosen model and make it visible to keys that already have the source. An approval checked only before a database wait can also expire before a write or lookup finishes.

## What Changes

- Offer a separate, one-use source confirmation to the administrator who completed a verified Gemini pilot enrollment. Keep sign-in and its result independent of setup.
- Prepare only the selected streaming text mapping. Preserve operator settings, refuse additions to assigned sources and check current authority at the final decision.
- Verify rollback and project isolation through the private dashboard API and internal client operations. Leave public registration, spending, key assignment and generation out of this step.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: constrain preparation of one Gemini project mapping and recheck approval after storage access.

## Impact

Private pilot dashboard routes, the worker's temporary selection state, Gemini project source transactions and lookups, integration tests and operator instructions. No migration or new dependencies.
