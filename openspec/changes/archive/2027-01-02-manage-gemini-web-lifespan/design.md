# Design

## Context

The web registry expects a current grant resolver and operation-specific decisions. Its lifetime and expiry sweep previously depended on the caller. The application already owns worker-local services, an ordered shutdown, a shared drain deadline and tracking of late HTTP client closes.

## Goals / Non-Goals

**Goals:** Connect an explicitly provided policy to a fresh registry within each lifespan. Release stale clients automatically and account for ownership during drain, failure and cancellation.

**Non-Goals:** Obtaining provider credentials, trusting inventory labels as proof of identity, publishing a model, changing the Gemini API pilot, or changing the server shutdown budget.

## Decisions

- Pass the trusted callbacks once at application construction. Use the same session factory as the local inventory. Publish the registry only after startup, clear the reference synchronously on exit and refuse admissions through retained references too.
- Keep a single sweep owner per enabled lifespan. Do not start a global or leader-elected scheduler: each registry owns only its own in-process clients. Use a stop signal to wake idle work and share existing close tasks with a sweep in progress.
- Reject handoff after drain begins, including following an asynchronous inventory read. Let admitted turns retain their existing delivery checks. Include pending inventory handoffs in the cleanup result even though ownership has not yet transferred.
- Track unfinished teardown with the application's existing HTTP client close tracker. Bound the wait by the remaining drain window, consume failures and feed the result into the existing clean shutdown gate.

## Risks / Trade-offs

- Delayed cleanup can outlive the immediate lifespan wait. The server still enforces the process exit deadline. The clean marker stays unavailable on incomplete teardown.
- A stale grant is refused immediately by the existing authorization path; idle reclamation may lag until the next sweep. A failed close remains quarantined. Emit only fixed diagnostics.
