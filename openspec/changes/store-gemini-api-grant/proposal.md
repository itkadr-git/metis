# Proposal

## Why

The internal Google owner check produces a short-lived grant. The existing catalog refresh operates only on stored accounts. Saving the grant first would replace working credentials even when Google denies the project or the selected model is absent.

## What Changes

- Verify the explicitly approved project, owner and selected model against a complete Gemini API inventory before writing the account.
- Commit the encrypted grant, expiry, project and observed models together. Distinguish creation from a reconnect targeting a specific stored generation.
- Preserve operator pauses and reject ambiguous or stale links. Keep manual onboarding separate from the verified identity namespace.

## Capabilities

### Modified Capabilities

- `account-providers`: atomic internal Gemini API enrollment and protection of the owner binding.

## Impact

Provider import, existing Gemini catalog reader, local persistence and tests. The release scope, database schema, API billing policy and client routing stay separate.
