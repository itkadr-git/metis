# Design

## Context

An account's project can change independently of its credential timestamp and ciphertext. The model catalog joins an account to its last successful synchronization. A project stamp previously left this join valid and a checked-out lease could still rotate credentials or mark the new project for sign-in.

## Goals / Non-Goals

- Scope discovery and selection to the requested project and to the caller's account restrictions. Check the original project on pinned owners and conditional lease operations, including the absence of a project.
- Invalidate only the affected provider/account's catalog evidence inside a project-changing write, including restore. Keep retries of a matching project idempotent.
- Preserve the existing release scope, database and backup formats. Model discovery is local evidence, separate from the provider's billing and live authorization checks.

## Decisions

- Use the existing project column and the catalog's `superseded` status. Clear the synchronization's grant and success markers; capabilities require that proof and a subsequent successful observation replaces them. Stop publication for an old synchronization attempt.
- Require the observed prior project for replacement. Guard the metadata write with ciphertext and the previous project in the same SQL statement. A matching existing project is a successful no-op for the same credentials.
- Compare the original project in the same statements as lifecycle and generation checks. Keep owner and selection project IDs private.
- Offline restore retains local synchronization metadata for compensation. An older document with no project clears that association. A failed restore returns the old proof with the account.

## Risks / Trade-offs

- A catalog needs another successful sync after a project switch. A false positive would expose an unverified model to a different project.
- A project can change while an upstream request is running. Existing exclusive slots stay with their current owner until settlement; stale writes cannot change the new project's credentials or sign-in state.
