# Proposal

## Why

A prepared Gemini project has no private client catalog entry point. Generic assignments are source-wide, can narrow access to other providers, and deliberately exclude Gemini. A pilot administrator needs an independent way to offer one prepared model to one test key and withdraw the offer.

## What Changes

- Allow a currently authorized pilot administrator to grant and revoke short-lived catalog visibility for one enrolled account, model and existing key.
- Require fresh authorization and key policy on private catalog reads, including after a key has warmed the authentication cache.
- Keep ordinary source assignments, key settings, public routes, generation and spending separate from discovery.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: bounded Gemini pilot client discovery and revocation.

## Impact

Private worker state and routes, pilot administrator permissions, integration tests and operator guide. No new persisted grants, payment changes or public model exposure.
