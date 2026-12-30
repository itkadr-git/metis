# Design

## Context

The SDK can fail while resuming before any user message is submitted or while waiting for a response after submission. Those outcomes need different retry semantics. Replaying the second case can duplicate model work; treating the first as terminal would reduce availability unnecessarily.

## Decisions

- Catch only SDK/runtime resume exceptions, preserving application authorization errors. Return HTTP 503 `copilot_resume_unavailable`; do not abort, delete or increment turns. A later call resumes the same session.
- Once `send_and_wait` starts, an exception has an unconfirmed outcome. Attempt `abort` and `delete_session` independently, swallowing only their cleanup errors, then mark the durable session cancelled with `copilot_turn_unconfirmed`. Do not increment turn count or replace usage metrics.
- Return HTTP 503 `copilot_turn_unconfirmed`. Later turns receive the existing safe not-found before runtime work, and repeated cancel returns the durable cancelled state without resuming.
- Add `state` to owner session usage so the terminal disable is observable alongside `last_error`. Prompt and assistant content remain excluded.

## Risks / Trade-offs

An unconfirmed turn is disabled even when a response might have completed remotely. This intentionally favors no duplicate work and a fresh user-created session over speculative reconciliation. Live acceptance must record the actual provider outcome separately and must not interpret local cancellation as proof of remote completion or non-completion.
