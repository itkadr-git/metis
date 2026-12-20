## 1. Scheduler core

- [x] 1.1 Add `app/modules/autologin/relogin.py` with identity mapping (marker first, unique email fallback), eligibility pre-checks, per-tick scan/enqueue budgets, and a secret-free tick report.
- [x] 1.2 Keep the module enqueue-only: no attempt claims, no supervisor or browser access; provide `build_auto_relogin_scheduler()` for future wiring without starting anything.

## 2. Tests

- [x] 2.1 Cover eligibility, duplicate suppression, cooldown, missing/ambiguous/owned identity, and non-reauth statuses in `tests/unit/test_autologin_relogin.py`.
- [x] 2.2 Cover tick bounds, the never-claims guard, and secret-free reporting.

## 3. Verification

- [x] 3.1 Run Ruff lint/format and ty on the new module and tests.
- [x] 3.2 Run the autologin unit suites and the new suite.
- [x] 3.3 Run strict OpenSpec change validation.

## Verification

Run `uv run ruff check app/modules/autologin/relogin.py tests/unit/test_autologin_relogin.py`, `uv run ruff format --check`, `uv run ty check app/modules/autologin/relogin.py`, `uv run pytest tests/unit/test_autologin_relogin.py tests/unit/test_autologin_local.py -q`, and `npx --yes @fission-ai/openspec@1.16.0 validate --type change --strict --no-interactive -- add-auto-relogin`.
