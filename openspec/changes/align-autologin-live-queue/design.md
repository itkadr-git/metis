# Design

## Context

The overview uses the local attempt lease. A window also needs an available browser handle on the serving worker. Inferring an ended attempt from a missing window double-counted a live owner wait in the console. The independently selected card could point at a completed or filtered-out record.

## Goals / Non-Goals

Align presentation for a common read state. Keep the existing priority of queue categories and the existing user confirmation steps. Do not start any work when selecting a filter or change the store, scheduler or account routing.

## Decisions

- Return the lease bit already read for the local record as an optional API field. Deriving it from text, elapsed time on the client or a screen request is unreliable. Keep older connector responses compatible.
- Use one classification pass for counts, filtered rows, active and next queued defaults. A deliberate selection wins within the visible list. A selection remembered from a previous visit is only a fallback after current work.
- Gate screen rendering as well as fetching on window availability: query data can remain cached after refresh. A live email attempt without a window stays on hold until a subsequent listing confirms the attempt has ended.

## Risks / Trade-offs

- The overview is a snapshot while the queue polls. Values can change between reads; compare both on a fixed fixture.
- Switching visible accounts during a refresh risks carrying input across rows. Bind any pending input to the selected record.
- Mixed versions omit the lease bit. Deploy both parts in the regular package; reverting the package requires no migration.
