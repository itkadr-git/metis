# Design

## Context

`ProxyService` passes the request's explicit account IDs to selection. Today a hard sticky miss only signals a futile wait for a caller-excluded owner. An account outside the assignment is filtered even earlier and receives the same recovery window as a busy owner.

## Goals / Non-Goals

Eliminate capacity waits on proven assignment conflicts while preserving the rejection and original owner. Leave soft affinity, health checks, quotas, explicit continuity errors and request budgets alone.

## Decisions

- Carry the explicit ID set as a frozen request snapshot to sticky selection. Compare the final resolved hard owner with that set only on `hard_affinity_saturated`. An absent scope is unrestricted. A filtered candidate list cannot prove lack of permission.
- Return an internal boolean separately from retry exclusions. The shared wait policy consumes it without logging the owner ID or re-reading a mapping that may have changed concurrently.
- Preserve the local no-wait decision when bridge creation or reattachment converts a selection into an HTTP exception. A private exception type carries that decision to the outer SSE loop without changing the wire error or trusting an upstream error string.
- Exercise the real HTTP entry point, checking the absence of capacity waits, upstream dispatch or mapping mutation. Pair the failure with a permitted owner under temporary load. Verify the bridge and direct WebSocket consumers.

## Risks / Trade-offs

The HTTP client can see the failure before a keepalive. Preserve the existing public error contract for each surface. Losing a provisional claim or an unresolved owner supplies no basis to infer an assignment conflict. Rollback is a revert with no database or configuration changes.
