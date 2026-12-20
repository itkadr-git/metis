## Mapping precedence

A Metis account maps to at most one autologin record. The onboarding marker's non-secret `account_id` is authoritative because the sign-in worker wrote it after importing that account's OAuth result. Records carrying a marker are excluded from the email index so a renamed or re-imported record cannot be claimed by a different seat sharing the old email. The email fallback requires exactly one unowned record with a case-insensitive email match; zero matches mean missing identity, several mean ambiguity, and both are skipped with a counted reason instead of guessing.

## Enqueue only, never claim

`LocalAutologinStore.claim_attempt` owns the retry gap, the queue-start gap, the halt/failure budget, and the single-active-attempt rule, and the browser supervisor is the only component allowed to spawn a worker after a claim. The scheduler stays strictly on the enqueue side of that boundary; a test-level guard asserts the store's attempt APIs are never called. Eligibility pre-checks mirror the claim gates (the batch importer already follows this precedent) so the queue does not accumulate entries the drainer would immediately bounce: cooldown defers re-enqueue until the claim retry gap has passed, and halted or failure-exhausted records are skipped until an operator rearms them.

## Bounded work

One tick examines at most a fixed number of Metis accounts (deterministically ordered) and writes at most a fixed number of queue entries. Truncation is reported as counted skip reasons and the remaining work is naturally retried on the next tick. The queue itself stays bounded by duplicate suppression: a record is never queued twice, and re-enqueue becomes possible only after the entry leaves the queue.

## Secrets

The tick report and logs carry autologin record numbers, account counts, and skip reasons only. Mapping reads the non-secret registry email and onboarding marker; credential state is reduced to a completeness boolean and never decrypted into scheduler memory beyond that check.

## Lifecycle wiring

The supervisor owns the only relogin loop: one task runs `AutoReloginScheduler.tick()` followed by the bounded queue drain each iteration, on a fixed 60 s module constant (the `manual=False` claim's own 90 s queue-start gap bounds the real attempt rate). `start_relogin_scheduler` is idempotent like `start_autopilot`, and it starts nothing when no internal browser factory is configured, so a half-configured internal backend cannot run a loop that can only fail. No new `CODEX_LB_*` setting: the loop is zero-config behind the existing `AUTOLOGIN_BACKEND=internal` switch in the app lifespan.

## Queue-draining attempt launcher

`LocalAutologinSupervisor.drain_queue()` claims at most one queued record per call. It pre-checks `current_attempt()` — while any attempt is active the single-active-attempt gate bounces every claim, so the scan is skipped instead of bouncing entries one by one — then walks the queue in FIFO order. Each candidate goes through `LocalAutologinStore.claim_attempt(n, manual=False)`, which enforces the halt/failure budget, the retry gap, the queue-start gap, and the single-active-attempt rule; the drainer never re-implements or bypasses those gates (entries a gate bounces stay queued and are retried by the next drain), and only a claimed record gets this supervisor's own worker started via the same `_spawn` path the manual start uses. One drain examines at most a fixed number of queue entries, so a long queue cannot turn a drain into an unbounded batch.

## Shutdown and ownership

`close()` cancels and awaits the relogin loop first (a queued drain must not race the stops below), then the SMS autopilot task, then every attempt worker — all under the existing `close_local_autologin_supervisor()` call the lifespan shutdown already makes, so no lifespan-specific teardown was added. The loop is not leader-gated, matching the SMS autopilot: the browser drives this host's local autologin store, so every replica with the internal backend enabled serves its own queue.
