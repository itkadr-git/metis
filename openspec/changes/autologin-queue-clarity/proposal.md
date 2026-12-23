# Autologin queue clarity on the dashboard

## Why

With large batches (hundreds of accounts) the automatic sign-in page answered "how many" but not "who is signing in now, who is waiting, and which account needs what". The three summary badges (total / queue / attention) and the flat account list forced operators to scan every row to find the one account that needs a phone number or caused a failure.

## What Changes

- Replace the three static summary badges with a queue overview that names the currently signing-in account (number, email, queue position) or, when nothing runs, the first queued account with its position.
- Add click-through filter chips with live counts: running / queued / needs action / errors / completed / all. Each account belongs to exactly one primary category (running > needs action > errors > queued > completed), so the chips partition the list.
- Show per-row queue position, the stop reason (last error text, halted state, or failed-attempt count) and one unambiguous primary action per row: open screen / enter phone / enter SMS code / open account / resume / retry sign-in. Row actions reuse the existing API endpoints without backend changes.
- All new strings ship in English and Russian through the existing i18n resources; no other locale is affected (autologin keys are excluded from upstream locale parity).

## Capabilities

### Modified Capabilities

- `autologin-console`: the dashboard queue view names the active sign-in, partitions accounts into actionable categories, and offers a per-row action.

## Impact

Frontend-only change in the autologin feature page, its i18n resources and tests. No API, schema, connector, scheduler, credential or CAPTCHA behavior changes.
