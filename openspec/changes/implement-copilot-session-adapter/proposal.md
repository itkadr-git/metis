# Proposal

## Why

Owner-bound Copilot accounts exist, but no user-scoped SDK session exists. A shared account key alone cannot prove who may resume a session, and the official multi-user SDK requires `mode: empty`, per-session authentication and explicit tools.

## What Changes

- Add durable Copilot session ownership with account and dashboard-user bindings.
- Add an SDK adapter using `microsoft-copilot-sdk` 2.x, per-user runtime storage, per-session token provider and `mode: empty`.
- Implement create, second-turn resume, model listing, cancellation and fresh access checks before each operation.
- Add an explicit `echo_marker` custom tool with approval evidence and prevent cross-user session access before any runtime call.

## Capabilities

### New Capabilities

- `copilot-session-v1`: owner-scoped SDK sessions, second turns, explicit tools and cancellation.

### Modified Capabilities

- `subscription-release-scope`: allow user-scoped SDK sessions while excluding shared pooling.
- `database-migrations`: durable Copilot session ownership.

## Impact

New session model and migration, SDK adapter, session repository/service/routes, one runtime dependency, OpenSpec and isolated tests. No shared runtime token, ambient tools, BYOK or paid overage changes.
