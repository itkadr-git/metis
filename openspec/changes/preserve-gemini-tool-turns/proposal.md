# Proposal

## Why

The earlier adapter discarded opaque signatures while emitting Responses calls and inserted a constant on replay. A missing result association was replaced by a made-up name. This loses the identity of the original model part and makes a multi-step tool exchange unreliable.

## What Changes

- Translate a completed Gemini function step into client-visible Responses items and retain scoped replay evidence for that step.
- Rebuild ordered function and result parts from validated full history. Fail locally for missing ownership, modified history or unsupported records.
- Keep the translation independent of transport, connector onboarding and project billing.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: require scoped, exact Gemini function step reconstruction, including parallel and sequential results.

## Impact

Internal adapter, routing specification and offline regression tests. No new endpoint, credentials, migration or provider registration.
