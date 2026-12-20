## Why

Metis accounts that enter `reauth_required` stay unroutable until an operator notices them and re-runs the browser sign-in by hand, even when the internal autologin backend already holds the matching record with complete sign-in credentials. The 1.32 milestone adds an automatic relogin path; this change delivers its isolated scheduler core.

## What Changes

- Add `app/modules/autologin/relogin.py` with an async `tick()` that maps current Metis account identities (onboarding marker account ID first, unique case-insensitive email fallback) onto internal autologin records.
- Enqueue only eligible records: `reauth_required` accounts whose mapped record has complete credentials, no halt, no exhausted failure budget, no cooldown, no active attempt, and no existing queue entry.
- Respect the existing claim ownership boundary: the tick only enqueues into the durable queue. Claiming attempts, the retry and queue-start gaps, the halt/failure budget, and the single-active-attempt rule remain owned by `LocalAutologinStore.claim_attempt`; the scheduler never starts a browser.
- Bound every tick (fixed scan and enqueue budgets) and keep the tick report and logs free of emails, passwords, TOTP secrets, and tokens.
- Leave the scheduler dormant: it is not started in the app lifespan in this change; wiring (and the queue drainer that turns entries into attempts) is a follow-up.

## Capabilities

### New Capabilities

- `autologin-relogin`: Scheduler core that enqueues reauth-required Metis accounts for automatic relogin without ever driving a sign-in attempt itself.

## Impact

New autologin scheduler module and unit tests only. No API, schema, CLI, dashboard, routing, or compatibility changes; no lifespan wiring; no new settings. Existing autologin queue, attempt, and onboarding state are reused unchanged.
