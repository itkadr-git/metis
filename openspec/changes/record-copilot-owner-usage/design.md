# Design

## Context

The official SDK exposes accumulated session totals through `session.usage.getMetrics`. These values are cumulative across main and sub-agent API calls. Per-call `assistant.usage` events are ephemeral, and quota snapshots describe account admission rather than the charge for one turn.

## Decisions

- Call `getMetrics` before stopping the runtime after a valid assistant response. Sum the per-model token usage once and replace all stored cumulative values with that snapshot.
- Use nullable columns for input/output/cache tokens, premium-request cost, nano-AIU and observation time. Existing sessions and unavailable values remain unknown rather than becoming zero.
- If metrics fail, complete the already-received assistant turn with `copilot_usage_unavailable`, increment the turn once and retain the previous metrics snapshot. Do not resend the prompt or fabricate a new total.
- `GET /api/provider-accounts/copilot/usage?accountKey=...` requires the same owner but no active grant, because revoking model access does not erase history. It performs no SDK call. Per-session rows expose lifecycle timestamps and safe errors; aggregate fields sum known values and are null when no observation exists.
- `totalNanoAiu` and `premiumRequestCost` retain their SDK units. The API has no dollar field and does not convert them into currency.

## Risks / Trade-offs

A failed metrics read leaves aggregates incomplete for that turn, explicitly marked by `last_error`. The API favors a successful assistant response with a visible usage warning over a retryable failure that could duplicate paid model work.
