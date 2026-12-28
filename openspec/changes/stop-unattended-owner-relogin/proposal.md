# Proposal

## Why

An owner challenge parked without a failure or halt was eligible again after 30 minutes. In one observation, 23 consecutive automatic starts selected the same record. The overview also displayed every console alert next to current pool reauthentication, including attempts on active or rate-limited accounts and records outside the pool.

## What Changes

- Stop unattended retries of parked owner challenges, including legacy parked states. Keep an explicit manual resume and preserve the operator step at timeout.
- Reconcile pool availability and current sign-in recovery with the console, separating historical and unrelated alerts. Retain the console's totals and present the action behind the stop where known.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `autologin-relogin`: require manual resume for a parked owner challenge, and account for the intersection between pool state, reauthentication and console records.

- `autologin-console`: group current email challenges with an explicit choice of account-bound provider authorization or confirmed pool removal.

## Impact

Internal scheduler, local attempt state, overview API and dashboard translations. No database migration or additional access to a provider.
