# Design

## Context

One expired test account appeared in manual sign-in throughout a held xAI exchange, the delay after HTTP 429 and a later rejection. The dashboard predicate and the setup precedence both tested access expiry before interpreting current attempt state.

## Goals / Non-Goals

**Goals:** Make recovery progress visible without inflating the manual action total. Show operators the earliest retry time and an explicit next action.

**Non-Goals:** Changing provider traffic, retry budgets, the credentials flow or eligibility to serve models.

## Decisions

- Classify lifecycle, grant timestamps and the stored attempt together in one read-only function for both surfaces. Use the existing setup states and optional details so older clients can decode progress. Expired models stay unavailable.
- Reuse the scheduler's delay. Show the earliest time as a lower bound. Mark a failed final exchange as consumed with a fixed reason under its existing ownership check. An abandoned claim ages out of progress.
- Use two neutral account filters for automatic progress, independent of the attention union. Retain the existing source filter and explicit catalog review for failed discovery. Do not poll unrelated providers during viewing.

- Keep the status readable in the horizontally scrollable provider table. A narrow table can compress a multiline label to 87px, where a pill radius clips its corners. Reserve a readable column and use a small radius for wrapped badges.

## Risks / Trade-offs

The overview is a snapshot; current records can resolve by the time the list opens. Preserve the empty group and provide a read-only refresh. A due retry still needs an eligible source and an enabled Guardian.
