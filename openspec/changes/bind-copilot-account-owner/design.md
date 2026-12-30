# Design

## Context

GitHub documents user-scoped Copilot SDK authentication and `mode: empty` for multi-user servers. The application must prove organization membership and quota, pass each user's GitHub token per session and explicitly allow tools. The existing provider account primary key is provider plus opaque account key; neither it nor `identity_subject` identifies the dashboard user who may resume execution.

## Goals / Non-Goals

Establish the ownership and migration boundary needed by later Copilot OAuth and session work. Preserve all existing accounts and backup version 1 compatibility. Do not expose a connector, call GitHub, add SDK dependencies, choose a billing account or enable paid overages.

## Decisions

- Add nullable `provider_accounts.owner_user_id` referencing `dashboard_users.id` with `ON DELETE SET NULL` and a lookup index. Existing rows remain unowned; owner deletion cannot delete credentials.
- Extend upsert with a preserve-by-default owner argument. Existing callers keep the current owner on credential refresh; creation without an explicit owner leaves NULL.
- Resolve owner-scoped reads in SQL by provider, account and exact owner. Do not infer ownership from email, account key or provider subject.
- Include the optional owner in backup version 1. Restoring a legacy document without it stores NULL, matching the other optional provider metadata.
- Keep the current release route boundary. P01 selects per-user OAuth and SDK sessions, per-session token, `mode: empty`, explicit tool allowlists and fresh organization/quota checks for later increments.

## Risks / Trade-offs

The migration rebuilds the small provider-account table in SQLite to add the foreign key. Ownerless historical rows cannot authorize user sessions; later routes must rebind them only after verified provider ownership. Backup documents remain version 1 because the new field is optional.
