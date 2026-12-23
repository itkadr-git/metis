# Design

## Context

The application already supports catalog discovery and provisioning for a saved grant. A completed device flow uses it, but a previously stored account may never invoke it, leaving no source and no models. The existing selection source preserves manual policies and grant ownership.

## Goals / Non-Goals

**Goals:** Reconcile previously stored active accounts after startup without a second discovery implementation, and expose the same state through existing APIs.

**Non-Goals:** Automatic adoption of conflicting/manual sources, continuous polling, inference acceptance, changing key assignments or credential lifecycle.

## Decisions

- Reuse `ensure_grok_subscription_source` and its grant fencing, stale-attempt protection and provisioning. Do not add another provider protocol or source implementation.
- Invoke one bounded discovery per eligible account through one leader-owned startup task after database and model-registry initialization. Keep it independent of the optional Codex-version warm-up, do not block the listener on provider I/O, and stop it through the bounded task-shutdown path; startup failure must leave the application available.
- Select only accounts with no attempt. Preserve any explicit binding and source configuration; absence of all sources is the only state that permits managed-source creation through the existing path.
- Preserve last-known-good models on catalog failure and surface the existing setup status for operator action.

## Risks / Trade-offs

- A provider may be slow or unavailable → keep startup discovery off the listener path and return a visible setup failure, not a fabricated catalog.
- Parallel discovery could choose an inconsistent source → use the repository's current-grant and attempt fencing; tests run real repository and service paths against a local provider stub.
- An operator changes source or account during startup → re-read before applying and let the existing revision/ownership rules reject the stale attempt.

## Migration Plan

No database change. Verify with an existing stored account, local provider stub and both client catalogs. On rollback, stop the new startup invocation; existing persisted source and inventory remain.
