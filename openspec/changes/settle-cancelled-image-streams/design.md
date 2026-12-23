## Decisions

Use the existing response transport finalization protocol. Cover both an unstarted body and cancellation while the body generator is suspended in a write. Release account resources before handing off usage settlement. Only the image route owns the scoped key reservation; it hands authoritative usage to tracked settlement, or releases the reservation if no billable image usage arrived. Cancellation or an auxiliary log failure must not strand that handoff.

The translator produces the SSE end marker before ASGI transport exit. The route hands settlement to tracked persistence before writing that marker, without waiting for a database commit. Transport exit closes the response body and invokes the same one-shot cleanup if the marker was never reached.

The internal Responses request carries the validated public image model as private, per-request metadata. Use it at the first log insert while retaining the host for dispatch, cache identity, and latency sampling. A later model rewrite can fail or select an unrelated request with the same response ID. Keep cancellation and error categories, pricing, and the original interruption detail. Cancellation during a native image POST is distinct from cancellation after a response. A failed log write must not schedule another generation.

## Verification

Use an isolated SQLite with the actual proxy and a synthetic upstream. Hold the iterators alive, block ASGI sends at deterministic boundaries and terminate the client. Check the original upstream close, active lease counters, one settlement and persisted quota before discarding the harness. Verify that repeated cancellation cannot interrupt cleanup, and a normal request still works afterward.
