# Design

## Context

Text and image turns share one exclusive profile. A negative decision can short-circuit the post-authorization check. A failure callback may then run before release, and cleanup can miss the withdrawal if the issuer restores the old evidence.

## Goals / Non-Goals

**Goals:** Make observed identity loss final across all turn exits and keep the original outcome. Keep unrelated profiles and valid grants usable.

**Non-Goals:** Issuing credentials, changing the sign-in flow, starting a network lookup on release, or altering public endpoints.

## Decisions

- Inspect the local grant after the authorization callback even on a negative result or exception. A release-only check would miss restoration during a failure notification.
- Inspect once more before making a held slot available. This covers cancellation during a read or a failed image settlement outside operation authorization. Reuse the registry's existing validity rules and cleanup sweep.
- Keep an operation denial distinct from revocation. Retiring every denied session would force healthy accounts to sign in again.

## Risks / Trade-offs

- A check observes only the state at that boundary. The trusted issuer remains responsible for withdrawing invalid evidence permanently.
- The extra lookup is synchronous and local. Release must always wake a pending closer, including on cancellation.
