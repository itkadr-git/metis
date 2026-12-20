## Why

Metis accounts that enter `reauth_required` stay unroutable until an operator notices them and re-runs the browser sign-in by hand, even when the internal autologin backend already holds the matching record with complete sign-in credentials. The 1.32 milestone adds an automatic relogin path; this change delivers its isolated scheduler core.

## What Changes

- Add `app/modules/autologin/relogin.py` with an async `tick()` that maps current Metis account identities (onboarding marker account ID first, unique case-insensitive email fallback) onto internal autologin records.
- Enqueue only eligible records: `reauth_required` accounts whose mapped record has complete credentials, no halt, no exhausted failure budget, no cooldown, no active attempt, and no existing queue entry.
- Respect the existing claim ownership boundary: the tick only enqueues into the durable queue. Claiming attempts, the retry and queue-start gaps, the halt/failure budget, and the single-active-attempt rule remain owned by `LocalAutologinStore.claim_attempt`; the scheduler never starts a browser.
- Bound every tick (fixed scan and enqueue budgets) and keep the tick report and logs free of emails, passwords, TOTP secrets, and tokens.
- Add a bounded supervisor queue-drainer: `LocalAutologinSupervisor.drain_queue()` claims at most one queued record per call through `LocalAutologinStore.claim_attempt` with `manual=False` and starts its own worker; entries a claim gate bounces stay queued for the next drain. The manual start path (`manual=True`) and the SMS autopilot loop keep their current behavior.
- Wire the scheduler into the Metis lifecycle: while `AUTOLOGIN_BACKEND=internal` is enabled, the app lifespan starts one owned relogin loop that runs the scheduler tick followed by the bounded queue drain (fixed cadence, no new settings); shutdown cancels and awaits the loop together with the SMS autopilot and every attempt worker. Other backends keep the scheduler dormant.

## Capabilities

### New Capabilities

- `autologin-relogin`: Scheduler core that enqueues reauth-required Metis accounts for automatic relogin without ever driving a sign-in attempt itself.

## Impact

New autologin scheduler module, a bounded supervisor queue-drainer, the internal-backend lifespan loop, and unit tests. No API, schema, CLI, dashboard, routing, or compatibility changes; no new settings. Existing autologin queue, attempt, and onboarding state are reused unchanged.
