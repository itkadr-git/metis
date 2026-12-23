# Reconcile autologin identity duplicates

## Why

Production contains duplicate local rows for the same ChatGPT identity. The active row owns the autologin record while its duplicate remains `reauth_required`. The scheduler rejects the duplicate because its ownership guard allows email fallback only for unowned records, so no automatic attempt starts. A ordinary import after browser sign-in would update the active row without removing the duplicate, leaving the condition repeatable.

## What Changes

- Allow an owned autologin record to map to a duplicate only when the owner and reauth-required row have the same non-empty upstream ChatGPT account ID, normalized email, and workspace ID.
- Keep email-only and ambiguous cross-account mappings forbidden.
- Make browser onboarding use the existing identity-aware account upsert so a successful sign-in replaces the canonical row and consolidates exact identity duplicates with their usage history.
- Preserve ordinary dashboard import behavior.

## Capabilities

### Modified Capabilities

- `autologin-relogin`: exact-identity duplicate mapping and identity-aware onboarding reconciliation.

## Impact

- Autologin scheduler projection and planning.
- Account service browser-onboarding entry point.
- Unit and integration regressions for mapping, ordinary imports, and duplicate consolidation.
