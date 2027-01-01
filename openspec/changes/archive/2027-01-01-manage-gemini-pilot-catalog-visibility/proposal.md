# Proposal

## Why

The private pilot lists the configured models but the operator has to construct administrative API calls to show one of them to an existing client. The account view needs a way to review the exact key, model, project and billing label, grant visibility and revoke it.

## What Changes

- Add a localized catalog dialog to eligible Gemini rows in the private pilot.
- Preview a single selected model for a named client key and require a second, explicit action to confirm temporary visibility.
- Offer explicit key-wide withdrawal after reopening the dialog, including when a confirmation reply was lost.
- Explain how to check the private catalog from the client. Keep catalog visibility separate from generation, billing approval and regular source assignments.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `account-providers`: dashboard control of temporary Gemini model visibility.

## Impact

Provider account UI, translations, tests and operator instructions. Reuse the private pilot catalog protocol and existing role boundaries.
