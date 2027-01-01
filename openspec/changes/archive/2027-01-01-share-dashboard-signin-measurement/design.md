# Design

## Context

The snapshot collector invokes the single-range service three times. Each range reloads the same present-day account data and scans sign-in files on the request loop. Provider lookup reparses the entire registry once per record.

## Goals / Non-Goals

**Goals:** isolate file I/O, bound registry reads, and make current pool values consistent within each generation.

**Non-Goals:** changing the executor, eligibility or claim checks; persistent caching, schema changes, new HTTP methods or timers.

## Decisions

- Prepare current account summaries, pool totals, windows and sync time once per group. Iterate the traffic queries serially using that group's observation time and database session. A standalone overview still uses a fresh group of one.
- Pass each finished range to the collector before querying the next range. This separates the three large serialization steps with existing asynchronous database reads. Publication still happens after every range is complete.
- Pass only frozen per-account projections to an owned worker and wait for completion on cancellation. Existing snapshot fencing and the read-only request path stay in place.
- Scope the local registry view to the coverage scan. Keep the existing provider eligibility rules and prevent a stale registry from being used by writes or later generations.

## Risks / Trade-offs

- The measurement describes one scan, not an atomic transaction across files. The next generation picks up edits. A failure during the shared scan applies to the whole generation, not a random subset of timeframes.
- Depend on read counts, ownership and result equivalence in automated tests. Measure latency independently on the same fixtures, avoiding a host-specific time threshold in CI.
