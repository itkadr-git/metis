# Proposal

## Why

The managed session lookup compares email and expiry supplied at attachment. This allows a caller to accidentally pair a valid inventory row with another prepared client or an overstated deadline. Account availability cannot confirm which user signed in.

## What Changes

- Resolve a current identity grant through a trusted, worker-local issuer configured when the registry is created. Remove the email and expiry inputs from the attachment call.
- Pin the grant to the exact client, transport, organization, stable account subject, verified address and finite deadline. Enforce a unique subject across current profiles.
- Deny stale or revoked evidence through the existing text, image and cleanup paths.

## Capabilities

### New Capabilities

### Modified Capabilities

- `model-source-routing`: require client-bound issuer evidence in managed Gemini Web handoffs.

## Impact

Internal Gemini Web sessions and tests. Existing text and image delivery continue using the same operation authorization and settlement controls. No database or public interface changes.
