# Proposal

## Why

The provider filter can display historic Gemini rows, but those rows cannot authorize a new connection. An administrator needs to select an approved project and model and understand what the metadata check permits before leaving Metis for Google.

## What Changes

- Add a dedicated, server-advertised Gemini API branch to the existing add dialog. Keep current restricted builds and older servers closed by default.
- Let a signed-in administrator choose a project label and a model, review the API billing boundary and explicitly approve one catalog check. Reset consent when the selection or permission changes.
- Hand off the confirmed selection using an opaque reference bound to the session. Keep project IDs, credentials and provider diagnostics out of the form.

## Capabilities

### Modified Capabilities

- `account-providers`: dashboard project selection, explicit consent and handoff for a deployment with a Gemini API pilot.

## Impact

Provider account dialog, translations, private project selection and tests. The default assembly retains the existing set of released connectors. Live project provisioning and the production release decision are separate.
