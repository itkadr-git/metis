# Proposal

## Why

After successful enrollment the pilot drops the flow reference and offers only Done. The administrator cannot review or prepare the selected model in the dashboard.

## What Changes

- Retain the completed attempt just for the current dialog and preview its single proposed mapping.
- Show the project, API billing mode, public name and a distinct action to confirm local setup or finish with just the saved account.
- Explain expired, refused and uncertain results with localized recovery, without automatic retries.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `account-providers`: dashboard continuation from verified enrollment into the approved source preview and confirmation.

## Impact

Private pilot UI, browser API bindings, translations, tests and operator instructions. Uses the existing project source contract; no new API, storage or client routes.
