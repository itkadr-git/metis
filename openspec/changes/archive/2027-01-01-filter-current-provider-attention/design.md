# Design

## Context

The dashboard counts persisted Codex lifecycle states, while the list can project a different status from quota windows. Grok setup already ignores catalog failures before the current grant and ignores catalog status on inactive accounts. The dashboard query previously counted both.

## Goals / Non-Goals

Make current issues traceable to rows and actions using existing authorized inventories. Do not fetch account secrets, trigger sign-in, change quotas, modify delivery, or reuse historical automatic sign-in failures as present issues.

## Decisions

Use one classification per row and derive counts and filters from the same functions. Use stored Codex lifecycle for dashboard groups where available. Rate limits and quota exhaustion remain distinct. The subscription cut-off is the start of the UTC day used by pool reporting, including the last valid date. Provider setup is considered only for active rows and visible, applicable setup metadata. Distinct issue categories can overlap, the union counts a record once. The existing display-status and tariff selectors still apply to normal lists. Switching to an issue resets narrowing controls and checked rows. Search within the group can narrow the results. Do not open an arbitrary Codex detail in a filtered issue group.

## Risks / Trade-offs

Dashboard snapshots and inventory reads can be captured at different times. Links carry only group keys; apply them to fresh inventory. A partial response must not imply a healthy pool. The SQL predicate and provider setup behavior are compared together with time fixed in an API test.
