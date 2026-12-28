# Design

## Context

The scheduler considers reauthentication accounts. The console counts sign-in records across providers. One count cannot stand in for the other. A parked challenge currently overwrites the last specific step with `owner_wait`, consumes no failure and can restart as soon as the cooldown expires.

## Goals / Non-Goals

Stop unattended loops and show the actual routing impact, recovery state and separate console totals. Preserve operator control, the existing eligibility rules for regular failures and the provider authentication requirements. No credential migration or automatic challenge handling.

## Decisions

- Treat `parked` as requiring an operator at both planning and locked claim time, even for old records. Preserve the final owner step and set the halt bit on new parks. Active operator waits keep their existing lease. Explicit manual resume remains available. The existing corrected-import path can clear a stale parked result when it explicitly rearms a record.
- Use the same one-to-one mapping for the dashboard breakdown and manual account actions. Prefer the owning marker and unambiguous unowned email fallback. Ambiguous, unrelated and non-Codex records stay in the console remainder. The scheduler's existing duplicate-repair exception never selects a manual action target.
- Park an outstanding email challenge on cancellation, browser failure or process recovery. A heartbeat that leaves the challenge resets the step, so later failures follow their own policy. Apply the same manual hold to legacy failed or expired email waits at planning, claim, import and console projection.
- Derive routable reauthentication and rate-limit counts from the existing pool iteration. Split pending into running, queued and cooldown. Count email and provider blockers from current reauthentication records only. Render the attention breakdown as secondary detail in all supported locales.

- Present current email challenges only for uniquely matched reauthentication accounts. Use the existing account-targeted authorization dialog for manual verification on the provider's page and the existing explicit account removal confirmation. Do not remove an account, change routing or start a new login just by viewing a group. Keep unresolved records separate from working accounts.

- Suspend the selected account's live usage-reset query while the sign-in console is open. The detail can refer to an unrelated account and requesting credits can refresh its credentials. Keep the local account list available for target validation.

## Risks / Trade-offs

Legacy parked entries with only `owner_wait` have lost their original reason. Leave the reason unspecified rather than inventing a challenge. Distinguish a missing metric on older snapshots from a measured zero. Rollback restores the previous dashboard; new parked records retain the existing halt flag understood by older workers.
