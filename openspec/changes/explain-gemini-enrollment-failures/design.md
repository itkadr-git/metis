# Design

## Context

The pilot wraps failures at multiple boundaries. A session check raises an enrollment exception inside the owner verifier; a changed proxy raises an owner exception inside the enrollment transaction. Both paths can lose the original category. The browser ignores all project-loading codes and uses a generic save warning for several pre-save failures.

## Goals / Non-Goals

Identify the corrective action at the current stage with a fixed, localized message. Preserve privacy, cancellation, single-use choices and explicit consent. No automatic retries, changes to billing, OAuth scopes or production defaults.

## Decisions

- Translate the two fixed authorization failures at the pilot boundary, where the stage and the cause are known. Keep general exception handlers restrictive. Test the returned code through HTTP while checking that the transaction is empty.
- Use one browser mapper for project loading, start and polling. Distinguish the Metis session from the Google owner; distinguish project quota from request frequency. Keep unknown messages out of UI state. A failed poll with uncertain outcome instructs the operator to check the list before starting over.
- Preserve the existing manual refresh of server choices. A fresh model selection always requires a new confirmation.

## Risks / Trade-offs

Only server-declared categories can be diagnosed precisely. Keep a safe fallback at each stage. Never infer a provider denial from an arbitrary HTTP failure or a quota reset time from a missing response header.
