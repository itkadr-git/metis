# Proposal

## Why

An address in the old Google AI registry or a manually entered subject cannot establish the owner of a Gemini API grant. The existing project catalog needs a verified identity before a project can be considered for access.

## What Changes

- Add an internal, short-lived Google authorization code flow for a deployment's own web client, bound to the initiating session and selected project.
- Check the returned grant and signed Google identity before returning a candidate to trusted application code. Keep credentials and upstream diagnostics out of rendered results.
- Keep project spending approval, storage, catalog checks and release of dashboard actions separate from the identity proof.

## Capabilities

### Modified Capabilities

- `account-providers`: verify a Gemini API owner through an isolated authorization flow.

## Impact

Internal provider services and tests only. Uses existing OIDC verification and PKCE utilities. No change to public routes, release scope, database schema or deployment settings.
