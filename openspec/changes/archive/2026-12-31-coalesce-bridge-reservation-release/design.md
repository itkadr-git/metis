# Design

## Context

Detachment flags a request as draining under the pending lock, then releases the gate and the API-key reservation outside it. A concurrent terminal handler or abort can still observe the reservation during that wait. On the baseline the SQLite transition was conditional and decremented the limit only once, but both callers went through the service.

## Goals / Non-Goals

Eliminate duplicate release calls for the same bridge turn. Keep independent reservations independent. Leave charge finalization, upstream routing and the database compare-and-set separate.

## Decisions

- Coordinate release on the request, never under a session-wide lock. A draining turn and a claimed turn in abort cleanup can have competing owners. Use the existing scheduler and cancellation-deferring wait to protect the release from cancellation of an owner.
- Protect the gate, reservation and last-owner retirement as one cleanup sequence for a pending turn. A durable replay or an abandoned claim has no pending owner to finish its cleanup: protect its release and flag reset together. Keep ordinary post-terminal detachment inline and leave live claims with their owner.
- Stop the heartbeat before release. Keep the reservation until completion so a failed attempt is recoverable. Account backoff and deferred health still follow successful settlement. Reclaim a failed attempt through the existing cleanup path; do not cache failures or start a retry loop.
- Check physical calls and effective quota changes separately. Keep real cancellation at all three points in the simulation. A waiter cancelled mid-write must leave the owned release running to completion. A planted extra release must fail the checker.

## Risks / Trade-offs

Holding the session lock across storage would stall unrelated turns. Clearing the reservation before a successful write would lose recovery on error. Use an independent reserve on the same limited key to detect a duplicate adjustment that clamping at zero could hide.
