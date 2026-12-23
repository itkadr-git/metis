## Why

Each Grok subscription request currently identifies a shared model source but loses the selected account. It is impossible to tell normal rotation from a busy preferred account, or an accounting estimate from missing provider usage, by reading the request log.

## What Changes

- Give account rows local random references and display the Grok reference in the account inventory and privileged request history.
- Record the actual routing decision at the last eligibility check, independent of response format and outcome.
- Mark usage as reported by the provider, successfully estimated for settlement, or unavailable. Protect cross-account search and display with dashboard permissions.

## Capabilities

### Modified Capabilities
- `model-source-routing`: selected Grok account, selection reason, visibility and usage provenance.
- `grok-auth`: operator correlation between account rows and request history.

## Impact

An additive database revision, Grok serving diagnostics, request-log API and dashboard. Existing history has no attribution. Price availability is tracked separately.
