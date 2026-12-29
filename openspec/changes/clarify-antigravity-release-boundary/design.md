# Design

## Context

The provider registry stores independent Google identities. Antigravity activation records and historical model inventory can coexist with a Gemini project grant. A provider descriptor describes storage compatibility; the serving contract and key assignments determine exposure.

## Goals / Non-Goals

**Goals:** Record the A01 release decision and exercise existing boundaries with overlapping identifiers, real database reads and application handlers.

**Non-Goals:** Agent implementation, enabling any connector, provider login, live acceptance or selection of a billing account.

## Decisions

- Keep the execution-mode review with the release scope. Record the alternative agent workflow as a proposal pending owner approval.
- Verify the negative case before any HTTP session or lease. Verify the positive control against a local Gemini fixture after independent model confirmation.
- Compare filtered and unfiltered account views exactly, deriving the expected Cursor reference from the original stored row. Retain the full before/after database comparison.

## Risks / Trade-offs

Offline tests prove isolation in the current build. They cannot establish a user's license, a right to use a cloud project, or the capabilities negotiated with an installed agent.
