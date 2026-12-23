## Why

The dashboard can confirm a Grok authorization with one saved account and zero model sources. The old device-flow tests synthesized a source by hand, or assumed a fixed model that was never discovered. A successful authorization and a usable source have separate failure modes.

## What Changes

- Retain encrypted provider-account onboarding and the existing subject identity. Prefer ID-token profile data and keep access expiry. Reuse this flow for the dashboard and worker.
- Read the account's own Responses model inventory, following the per-account observation semantics of Sub2API. No invented model, provider fallback, API-key grant or inference call.
- Record the latest attempt separately from the last successful inventory. Reject late observations, preserve operator control over existing sources and keep refresh failures separate from sign-in.
- Provision a single managed source for the pool and require explicit source assignment. Let the dashboard retry catalog setup for the stored account without another device exchange.

## Impact

Adds derived catalog tables, a protected dashboard sync operation and an optional setup result on successful Grok device authorization. The current slice covers source setup and the selection guard; client model-list publication, full key-assignment wizard, non-streaming conversion, quota reporting and live acceptance are separate checks. No change to Codex routing or cache identity.
