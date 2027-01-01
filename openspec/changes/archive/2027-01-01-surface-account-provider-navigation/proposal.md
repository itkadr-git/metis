# Proposal

## Why

The production Accounts screen puts the second account list below Codex routing diagnostics. Filtering an empty Gemini inventory advertises Grok. Reload loses the choice and a failed fetch can display a false empty state. Operators need the stored inventory and the applicable next action on opening Accounts.

## What Changes

Add provider navigation and saved-record counts at the top of Accounts, preserve links and history, search visible account identities across providers, and distinguish an empty inventory from unavailable controls, failed loading and access restrictions. Keep the existing provider lifecycle and authentication boundaries.

## Capabilities

### New Capabilities

### Modified Capabilities

- `account-providers`: make stored provider identities discoverable on the Accounts page.

## Impact

Accounts and provider-account React views, locale strings, tests and operator instructions. Existing APIs, no data migrations.
