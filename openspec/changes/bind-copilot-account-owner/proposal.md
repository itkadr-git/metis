# Proposal

## Why

The official Copilot SDK requires per-user tokens and session isolation, but provider accounts currently have no durable link to the dashboard user. An opaque account key or provider subject cannot authorize a later resume. P01 confirms the user-scoped SDK mode; P02 needs that ownership boundary before OAuth routes are introduced.

## What Changes

- Add a nullable dashboard-user owner to provider accounts, preserving existing rows and backup compatibility.
- Add a repository lookup that returns an account only to its exact owner.
- Record the selected Copilot SDK execution boundary: per-session user token, `mode: empty`, explicit tools, organization and quota checks.
- Cover two users, legacy rows, owner deletion, backup and migration upgrade/downgrade.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `account-providers`: durable owner binding and owner-scoped account lookup.
- `database-migrations`: linear additive owner column, foreign key and index.

## Impact

Provider account ORM and repository, one Alembic revision, backup codec/restore, OpenSpec and isolated tests. OAuth routes, SDK sessions, generation and production deployment are outside this slice.
