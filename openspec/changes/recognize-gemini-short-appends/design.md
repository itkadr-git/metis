# Design

## Context

The existing digest window protects anonymous thread matching against accidental matches on generic openings. Gemini already has an explicit, scoped conversation reference before it observes history. Reusing the anonymous threshold there reported a reset on a full one-message replay followed by a question.

## Goals / Non-Goals

**Goals:** Identify exact short appends in the same conversation and distinguish them from replacement. Preserve the existing size and time bounds.

**Non-Goals:** Changing anonymous thread matching, routing, signed replay, provider accounting or the interpretation of measured cache hits.

## Decisions

- Record whether the bounded window captured every submitted message. Only when both snapshots are complete may a full prefix be recognized without a minimum length. Reuse the existing instruction-scoped digests and the existing sliding-window comparison otherwise.
- Keep the exception inside Gemini diagnostics. Store only a completeness flag alongside existing digests. Publish only through the existing successful completion path.

## Risks / Trade-offs

A large message can cut off the start of a window. A retained tail alone cannot prove a short append. The existing conservative rule still applies in this case. Counts reported by the provider may be missing, zero or positive independently of local overlap.
