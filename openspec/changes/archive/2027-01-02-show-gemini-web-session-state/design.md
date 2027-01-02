# Design

## Context

The application owns an optional, worker-local web session registry. The existing inventory fetch reads only stored metadata and the dashboard validates its exact response shape. A worker can report a grant and a held slot but not another worker's sessions or permission to run a particular model.

## Goals / Non-Goals

**Goals:** Show the local state at refresh, let the operator isolate a group and search within it, and keep the original metadata contract available.

**Non-Goals:** Connecting to the legacy service, issuing grants, probing providers, scheduling login or changing account health and model routing.

## Decisions

- Extend the existing protected GET only on explicit request. A missing snapshot field denotes an older metadata-only server. A disabled registry is different from an enabled registry with no attached client.
- Share a pure inspection function with the request guard. Only the serving or cleanup paths latch invalidation. Match the imported identity before inspecting a client. Report one state with cleanup and invalid grants taking precedence over a held slot. Completed cleanup removes the local client.
- Derive the controls and totals from one response before paginating. Keep state selection local and show when the result was received. Preserve reload, error, permission and operator-change handling.

## Risks / Trade-offs

- A snapshot can become stale or a different replica can answer a later request. Show worker scope and refresh time rather than promise fleet-wide availability.
- Older dashboards have a strict decoder. Requests without the opt-in parameter retain their original fields and values.
