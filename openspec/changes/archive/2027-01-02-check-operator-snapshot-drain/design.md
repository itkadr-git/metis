# Design

## Context

The existing drain status observes registered process work synchronously. A reservation can outlive that work. The restore rehearsal demonstrated equal usage totals with different settled and reserved amounts.

## Goals / Non-Goals

**Goals:** let an operator distinguish unfinished requests, bridge work, detached persistence and open database reservations while preparing a snapshot under a reversible drain.

**Non-Goals:** creating a backup, authorizing a restart, changing admission, reconciling historical writes, releasing reservations or changing the preStop deadline.

## Decisions

- Use a separate loopback GET, excluded from its own in-flight count. Require the existing raw peer and resolved client check before observing the process. Do not query the database from the existing lightweight status.
- Require the same unexpired reversible drain, bridge barrier and service instance before and after the database read. Share the bridge work counters without invoking the lightweight status endpoint's marker cleanup. Read registered persistence owners, then recheck the drain after the last callback because a signal may commit shutdown synchronously. Idle sockets are allowed, missing observations are not.
- Only after a quiet process observation, group the two outstanding reservation states in a single indexed query using the background session. Bound the read by one second and the remaining drain time. Return only fixed reasons and aggregate counts, with no-store caching.

## Risks / Trade-offs

- Work can change during the read. Recheck process state after closing the read session. A clear sample is not a lock; keep other writers and new traffic out until the maintenance step finishes.
- The ledger is database-wide but process observations are local. Coordinate each replica separately on a shared store. An older installation may not support this check.
