## 1. Scheduler core

- [x] 1.1 Add `app/modules/autologin/relogin.py` with identity mapping (marker first, unique email fallback), eligibility pre-checks, per-tick scan/enqueue budgets, and a secret-free tick report.
- [x] 1.2 Keep the module enqueue-only: no attempt claims, no supervisor or browser access; provide `build_auto_relogin_scheduler()` for future wiring without starting anything.

## 2. Tests

- [x] 2.1 Cover eligibility, duplicate suppression, cooldown, missing/ambiguous/owned identity, and non-reauth statuses in `tests/unit/test_autologin_relogin.py`.
- [x] 2.2 Cover tick bounds, the never-claims guard, and secret-free reporting.

## 4. Lifecycle wiring

- [x] 4.1 Add the bounded `LocalAutologinSupervisor.drain_queue()` (one `manual=False` claim per call, gate-bounced entries stay queued, bounded candidate scan) and the single owned relogin loop (tick + drain, fixed cadence, idempotent start, no-op without a browser factory).
- [x] 4.2 Start the loop in the app lifespan only when `autologin_backend == "internal"`; shutdown cancels and awaits it through `close_local_autologin_supervisor()` without touching the manual start path or the SMS loop.

## 5. Wiring tests

- [x] 5.1 Deterministic supervisor tests: queue ordering, gate-error skip-and-keep, active-attempt suppression, bounded candidates, rejection without a worker or after close, single-owner loop and shutdown cancellation.
- [x] 5.2 Tick-to-drain integration test across the scheduler core and the supervisor.

## Verification

Run `uv run ruff check app/modules/autologin/relogin.py app/modules/autologin/local/supervisor.py app/main.py tests/unit/test_autologin_relogin.py tests/unit/test_autologin_supervisor.py`, `uv run ruff format --check`, `uv run ty check app/modules/autologin/relogin.py app/modules/autologin/local/supervisor.py app/main.py`, `uv run python scripts/check_settings_tiers.py`, `uv run pytest tests/unit/test_autologin_relogin.py tests/unit/test_autologin_supervisor.py tests/unit/test_autologin_local.py tests/unit/test_autologin_sms_autopilot.py tests/unit/test_autologin_service.py -q`, and `npx --yes @fission-ai/openspec@1.16.0 validate --type change --strict --no-interactive -- add-auto-relogin`.
