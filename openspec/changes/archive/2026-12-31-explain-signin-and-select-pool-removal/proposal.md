# Proposal

## Why

Operators cannot tell why a particular automatic sign-in stopped or distinguish past attempts on working accounts from current recovery work. Removing chosen accounts one at a time also increases the chance of acting on the wrong entry in a large pool.

## What Changes

Explain the latest recorded sign-in outcome next to each attempt and break down current stops on the overview. Offer explicit, reviewed multi-selection in Accounts and email recovery, using the existing history-preserving pool deletion operation per chosen account.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `autologin-relogin`: reconcile current stopped accounts with safe reason counts.
- `autologin-console`: distinguish current and historical outcomes and select eligible email-code recoveries.
- `account-deletion`: support reviewed multi-selection and per-target results.

## Impact

Additive dashboard and local console projections, localized operator UI, tests and docs. No new service, storage migration or change to retry policy.
