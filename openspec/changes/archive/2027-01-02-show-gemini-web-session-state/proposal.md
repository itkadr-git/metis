# Proposal

## Why

The web inventory always says sign-in is unverified, even for a profile currently serving a turn. Operators need to distinguish a disabled web registry, an imported profile without a session, a busy client and an expired or withdrawn grant.

## What Changes

- Offer an opt-in, read-only snapshot of this worker's web sessions through the existing protected inventory endpoint. Preserve the metadata-only response for existing callers.
- Show a localized state, counts and filters on Accounts → Gemini. Keep web profiles separate from API accounts, issue counts and model access.
- Document which observations are local to the reporting worker and how to interpret them.

## Capabilities

### New Capabilities

### Modified Capabilities

- `provider-inventory-review`: describe the operator's snapshot, privacy constraints and state filtering.

## Impact

Web session registry, administrator dashboard API, account inventory, translations, tests and operator instructions. No database or routing changes.
