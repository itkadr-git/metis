# Proposal

## Why

Gemini Web image delivery currently requires an injected media reader. A caller with an authorized, prepared session needs a built-in way to fetch the confirmed image while retaining that session's access and size limits.

## What Changes

- Read confirmed image bytes through the originating web transport when no custom reader is supplied.
- Validate HTTPS destinations and response framing, bound any same-origin location hops, and close individual responses on every exit.
- Exercise the complete image exchange, including revocation, oversized results, interrupted transfers and connection reuse.

## Capabilities

### New Capabilities

### Modified Capabilities

- `model-source-routing`: constrain the built-in media download to the authorized Gemini Web turn.

## Impact

Internal Gemini Web image delivery, transport contract and tests. The session owner still supplies the prepared client and authorization and settlement decisions. No dependency, service, public routing or enrollment change.
