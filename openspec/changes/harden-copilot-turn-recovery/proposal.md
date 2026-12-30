# Proposal

## Why

A Copilot resume or send exception currently escapes without a stable product error or durable outcome. A caller cannot distinguish a retryable pre-prompt failure from an unconfirmed model turn and may repeat paid work.

## What Changes

- Map resume failures before prompt submission to `copilot_resume_unavailable` while preserving the active session for a later resume.
- After send begins, treat exceptions as unconfirmed: best-effort abort and delete, disable the durable session and return `copilot_turn_unconfirmed` without replaying the prompt.
- Preserve the turn count and previous usage on unconfirmed outcomes; expose lifecycle state and the safe error in owner usage.
- Keep repeated cancellation idempotent and verify that abort failure does not prevent local disable.

## Capabilities

### Modified Capabilities

- `copilot-session-v1`: retryable resume failures and terminal unconfirmed turns.

## Impact

Copilot manager, owner usage schema, fake-SDK integration regressions and documentation. No schema migration, automatic retry or live-provider claim. Live task/tool acceptance remains a separate P05 step.
