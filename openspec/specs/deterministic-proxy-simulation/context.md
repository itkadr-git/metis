# Deterministic proxy simulation

## Bridge settlement

The [turn lifecycle checker](spec.md#requirement-bridge-turn-lifecycle-schedule-checking-proves-exactly-once-settlement)
uses the production bridge handlers and a recorded storage boundary. A virtual
clock makes races reproducible without a live provider. The default schedules
vary the relative timing of the account lease and reservation writes: uniform
10 ms, uniform 30 ms, slower reservation, and slower account lease.

A single counter change can hide several calls because storage accepts only
the first transition from `reserved`. The checker records each call separately
and counts interruptions. For example, a terminal task can be cancelled while
a detached request is waiting for its write. The cancellation reaches the
waiter, the shared release finishes, and the recorded row changes once.

A negative control deliberately issues the same release twice. Even though the
second call leaves the counter alone, its presence fails the check. The
[bridge cleanup contract](../responses-api-compat/spec.md#requirement-overlapping-bridge-cleanup-shares-the-api-key-release)
also covers storage errors and later recovery, exercised separately from the
successful-write schedules.
