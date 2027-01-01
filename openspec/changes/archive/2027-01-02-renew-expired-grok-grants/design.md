# Design

## Context

The startup task discovers accounts with no recorded catalog attempt. An established account with expired access and a successful inventory is skipped by startup, discovery, preview and serving. The Codex claim table references Codex account IDs. Grok has a separate provider identity, encrypted grant and per-account observation with an attempt ID.

## Goals / Non-Goals

**Goals:** Restore previously confirmed Grok access automatically on expiry with the existing Guardian switch. Keep ownership, observation and key boundaries.

**Non-Goals:** Interactive login, provider password flows, manual source adoption, new model assignments, proactive rotation of live access and inference probes.

## Decisions

- Use a separate, bounded leader pass under the existing Auth Guardian control. Its cadence follows access expiry independently of Codex age-based refresh. Skip when election is off or the process drains.
- Claim a previously confirmed, now expired generation by conditional update of its catalog attempt before the OAuth exchange. This makes an interrupted or ambiguous single-use exchange ineligible for automatic replay. Permit one delayed retry on a definite HTTP 429 or server error. Resolve the service route before claiming, and close the transaction before network I/O.
- Verify the original active subject, encrypted generation and attempt again after I/O. Use existing credential rotation and persist the catalog handoff in the same transaction. Rediscover before routing, reusing normal discovery and billing but skipping source provisioning. Reject stale publication through the existing attempt guard.

- Keep the switch beside its label, with full-width help and wrapping inheritance controls on small screens. At 320px an unwrapped Russian reset button consumed 205px of a 142px text column and pushed the switch outside the card.

## Risks / Trade-offs

- A worker lost after claiming may require operator authorization. Blind replay could consume a rotating grant twice. A rejected grant requires manual sign-in; a successful rotation with failed discovery needs a catalog check only.
- An expired account remains unavailable between expiry and successful publication. Working accounts stay eligible, and a disabled Guardian or disabled leader election leaves recovery manual.
